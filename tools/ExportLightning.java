/* Probe the installed, pinned Java 26.1 lightning entity and its block rules. */
import com.google.gson.Gson;
import com.google.gson.JsonParser;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Predicate;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.Holder;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.*;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.tags.BlockTags;
import net.minecraft.util.RandomSource;
import net.minecraft.world.Difficulty;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.LightningBolt;
import net.minecraft.world.flag.FeatureFlagSet;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.item.HoneycombItem;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.biome.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.level.levelgen.synth.SimplexNoise;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

public final class ExportLightning {
    private static final BlockPos ORIGIN = new BlockPos(-3, 66, 17);
    private static final UUID UUID_VALUE = UUID.fromString("9db1cdb2-481e-4533-9d92-86d915d1701c");
    private static final int ID = 312;

    private static final class World extends ServerLevel {
        Map<BlockPos, BlockState> blocks;
        List<Object> signals;
        List<Object> hitBoxes;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public Difficulty getDifficulty() { return Difficulty.EASY; }
        @Override public FeatureFlagSet enabledFeatures() { return FeatureFlags.VANILLA_SET; }
        @Override public boolean canSpreadFireAround(BlockPos pos) { return false; }
        @Override public BlockState getBlockState(BlockPos pos) {
            return blocks.getOrDefault(pos, Blocks.AIR.defaultBlockState());
        }
        @Override public boolean setBlock(BlockPos pos, BlockState state, int flags) {
            blocks.put(pos.immutable(), state);
            return true;
        }
        @Override public void updateNeighborsAt(BlockPos pos, Block block, net.minecraft.world.level.redstone.Orientation orientation) {}
        @Override public void scheduleTick(BlockPos pos, Block block, int delay) { signals.add(delay); }
        @Override public void levelEvent(Entity entity, int event, BlockPos pos, int data) {
            signals.add(List.of(event, data));
        }
        @Override public void gameEvent(Holder<GameEvent> event, Vec3 pos, GameEvent.Context context) {}
        @Override public List<Entity> getEntities(Entity entity, AABB box, Predicate<? super Entity> predicate) {
            hitBoxes.add(List.of(box.minX, box.minY, box.minZ, box.maxX, box.maxY, box.maxZ));
            return List.of();
        }
        @Override public List<ServerPlayer> getPlayers(Predicate<? super ServerPlayer> predicate) { return List.of(); }
    }

    private static final class Bolt extends LightningBolt {
        boolean discarded;
        Bolt(Level world) { super(EntityType.LIGHTNING_BOLT, world); }
        @Override public void baseTick() {}
        @Override public void remove(Entity.RemovalReason reason) { discarded = true; }
    }

    private static Field field(Class<?> owner, String name) throws Exception {
        var field = owner.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    private static void bindSoulFireBases() throws Exception {
        // Bootstrap does not load datapack tags. Bind the stock tag from the same JAR.
        var resource = ClassLoader.getSystemResourceAsStream("data/minecraft/tags/block/soul_fire_base_blocks.json");
        var bind = Holder.Reference.class.getDeclaredMethod("bindTags", Collection.class);
        bind.setAccessible(true);
        try (var reader = new InputStreamReader(Objects.requireNonNull(resource), StandardCharsets.UTF_8)) {
            for (var entry : JsonParser.parseReader(reader).getAsJsonObject().getAsJsonArray("values")) {
                var block = BuiltInRegistries.BLOCK.getValue(Identifier.parse(entry.getAsString()));
                bind.invoke(block.builtInRegistryHolder(), List.of(BlockTags.SOUL_FIRE_BASE_BLOCKS));
            }
        }
    }

    private static String wire(Packet<? super ClientGamePacketListener> packet, RegistryAccess registries) {
        var protocol = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registries)).codec();
        var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), registries);
        try {
            protocol.encode(buf, packet);
            return ByteBufUtil.hexDump(buf);
        } finally {
            buf.release();
        }
    }

    private static List<Object> lifecycle(World world, int flashes, long seed, boolean visual) throws Exception {
        var bolt = new Bolt(world);
        bolt.setPos(Vec3.atBottomCenterOf(ORIGIN));
        bolt.setVisualOnly(visual);
        var life = field(LightningBolt.class, "life");
        var remaining = field(LightningBolt.class, "flashes");
        remaining.setInt(bolt, flashes);
        field(Entity.class, "random").set(bolt, RandomSource.create(seed));
        var samples = new ArrayList<Object>();
        while (!bolt.discarded && samples.size() < 40) {
            world.hitBoxes.clear();
            bolt.tick();
            samples.add(List.of(life.getInt(bolt), remaining.getInt(bolt), bolt.discarded, List.copyOf(world.hitBoxes)));
        }
        if (!bolt.discarded) throw new IllegalStateException("bolt did not finish");
        return samples;
    }

    private static Object noise(String name) throws Exception {
        var noise = field(Biome.class, name).get(null);
        var owner = noise.getClass();
        var layers = new ArrayList<String>();
        for (var layer : (SimplexNoise[]) field(owner, "noiseLevels").get(noise)) {
            if (layer == null) {
                layers.add("");
                continue;
            }
            var table = (int[]) field(SimplexNoise.class, "p").get(layer);
            byte[] raw = new byte[256];
            for (int i = 0; i < raw.length; i++) raw[i] = (byte) table[i];
            layers.add(HexFormat.of().formatHex(raw));
        }
        return List.of(field(owner, "highestFreqInputFactor").getDouble(noise),
                       field(owner, "highestFreqValueFactor").getDouble(noise), layers);
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        bindSoulFireBases();
        var registries = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        world.blocks = new HashMap<>();
        world.hitBoxes = new ArrayList<>();
        world.signals = new ArrayList<>();
        field(Level.class, "random").set(world, RandomSource.create(9L));
        var data = new LinkedHashMap<String, Object>();
        var position = Vec3.atBottomCenterOf(ORIGIN);
        var type = EntityType.LIGHTNING_BOLT;
        data.put("entity", BuiltInRegistries.ENTITY_TYPE.getId(type));
        data.put("tracking_chunks", type.clientTrackingRange());
        data.put("update_interval", type.updateInterval());
        data.put("spawn", wire(new ClientboundAddEntityPacket(ID, UUID_VALUE, position.x, position.y, position.z,
                0F, 0F, type, 0, Vec3.ZERO, 0D), registries));
        data.put("remove", wire(new ClientboundRemoveEntitiesPacket(ID), registries));
        var lifecycle = new ArrayList<Object>();
        for (int count = 1; count <= 3; count++) {
            for (int seed = 0; seed < 4; seed++) lifecycle.add(List.of(count, seed, false, lifecycle(world, count, seed, false)));
        }
        lifecycle.add(List.of(3, 2, true, lifecycle(world, 3, 2, true)));
        data.put("lifecycle", lifecycle);

        var flux = new ArrayList<Object>();
        var copper = new ArrayList<Object>();
        var fire = (FireBlock) Blocks.FIRE;
        var burn = FireBlock.class.getDeclaredMethod("canBurn", BlockState.class);
        burn.setAccessible(true);
        var soul = SoulFireBlock.class.getDeclaredMethod("canSurviveOnBlock", BlockState.class);
        soul.setAccessible(true);
        var waxed = HoneycombItem.WAX_OFF_BY_BLOCK.get();
        byte[] fireFlags = new byte[Block.BLOCK_STATE_REGISTRY.size()];
        for (BlockState state : Block.BLOCK_STATE_REGISTRY) {
            int id = Block.getId(state);
            if (state.getBlock() instanceof LightningRodBlock rod) {
                var down = state.setValue(LightningRodBlock.POWERED, false);
                var up = state.setValue(LightningRodBlock.POWERED, true);
                boolean powered = state.getValue(LightningRodBlock.POWERED);
                var getter = EmptyBlockGetter.INSTANCE;
                var weak = Arrays.stream(Direction.values()).mapToInt(d -> state.getSignal(getter, ORIGIN, d)).toArray();
                var strong = Arrays.stream(Direction.values()).mapToInt(d -> state.getDirectSignal(getter, ORIGIN, d)).toArray();
                world.signals.clear();
                rod.onLightningStrike(state, world, ORIGIN);
                flux.add(List.of(id, Block.getId(down), Block.getId(up), powered, weak, strong,
                                 List.copyOf(world.signals)));
            }
            if (state.getBlock() instanceof WeatheringCopper) {
                copper.add(List.of(id, Block.getId(WeatheringCopper.getFirst(state)),
                    WeatheringCopper.getPrevious(state).map(Block::getId).orElse(-1)));
            } else if (waxed.containsKey(state.getBlock())) {
                copper.add(List.of(id, -1, -1));
            }
            if ((boolean) burn.invoke(fire, state)) fireFlags[id] |= 1;
            if ((boolean) soul.invoke(null, state)) fireFlags[id] |= 2;
        }
        data.put("rods", flux);
        data.put("rod_range", LightningRodBlock.RANGE);
        data.put("copper", copper);
        data.put("noise", List.of(noise("TEMPERATURE_NOISE"), noise("FROZEN_TEMPERATURE_NOISE"), noise("BIOME_INFO_NOISE")));
        var samples = new ArrayList<Object>();
        var temperatureAt = Biome.class.getDeclaredMethod("getHeightAdjustedTemperature", BlockPos.class, int.class);
        temperatureAt.setAccessible(true);
        for (boolean frozen : new boolean[]{false,true}) for (float temperature : new float[]{-.5F,.12F,.15F,.2F,.5F}) {
            var biome = new Biome.BiomeBuilder().hasPrecipitation(true).temperature(temperature).downfall(.5F)
                .temperatureAdjustment(frozen ? Biome.TemperatureModifier.FROZEN : Biome.TemperatureModifier.NONE)
                .specialEffects(new BiomeSpecialEffects.Builder().waterColor(0).build())
                .mobSpawnSettings(MobSpawnSettings.EMPTY).generationSettings(BiomeGenerationSettings.EMPTY).build();
            for (int i = -14; i <= 14; i++) {
                int sea = 62 + (i & 1);
                var pos = new BlockPos(i * 79 - 12, 120 + i * 4, 76 - i * 37);
                samples.add(List.of(temperature, frozen, pos.getX(), pos.getY(), pos.getZ(), sea,
                    Float.floatToIntBits((float) temperatureAt.invoke(biome, pos, sea)), biome.getPrecipitationAt(pos, sea).name()));
            }
        }
        data.put("precipitation", samples);
        var directory = Path.of(args[0]);
        Files.write(directory.resolve("native-fire-ignition.bin"), fireFlags);
        Files.writeString(directory.resolve("native-lightning.json"), new Gson().toJson(data));
    }
}
