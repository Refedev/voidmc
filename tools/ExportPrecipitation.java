/* Execute 26.1 precipitation, cauldron and snow support logic on controlled columns. */
import com.google.gson.Gson;
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Predicate;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.*;
import net.minecraft.util.RandomSource;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.level.*;
import net.minecraft.world.level.biome.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.chunk.*;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.level.gamerules.GameRules;
import net.minecraft.world.level.levelgen.Heightmap;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.level.material.*;
import net.minecraft.world.phys.*;

public final class ExportPrecipitation {
    private static final BlockPos SURFACE = new BlockPos(8, 64, -8);
    private static final BlockPos FLOOR = SURFACE.below();
    private static final int WATER = 2, SUPPORT = 1, SNOWY_TOP = 4;

    private static final class Draw extends LegacyRandomSource {
        List<Integer> bounds = new ArrayList<>();
        float value;
        int integer;
        Draw() { super(0L); }
        @Override public int nextInt(int bound) { bounds.add(bound); return integer; }
        @Override public float nextFloat() { return value; }
    }

    private static final class World extends ServerLevel {
        Map<BlockPos, BlockState> cells;
        Holder<Biome> climate;
        GameRules rules;
        Draw draw;
        int blockLight;
        boolean rain;
        int samples;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public int getMinY() { return -64; }
        @Override public int getHeight() { return 384; }
        @Override public int getHeight(Heightmap.Types type, int x, int z) { return SURFACE.getY(); }
        @Override public int getSeaLevel() { return 63; }
        @Override public GameRules getGameRules() { return rules; }
        @Override public Holder<Biome> getBiome(BlockPos pos) { return climate; }
        @Override public BlockState getBlockState(BlockPos pos) { return cells.getOrDefault(pos, Blocks.AIR.defaultBlockState()); }
        @Override public FluidState getFluidState(BlockPos pos) { return getBlockState(pos).getFluidState(); }
        @Override public int getBrightness(LightLayer light, BlockPos pos) { return light == LightLayer.BLOCK ? blockLight : 15; }
        @Override public RandomSource getRandom() { return draw; }
        @Override public boolean isRaining() { return rain; }
        @Override public boolean setBlock(BlockPos pos, BlockState state, int flags) {
            cells.put(pos.immutable(), state);
            return true;
        }
        @Override public List<Entity> getEntities(Entity entity, AABB box, Predicate<? super Entity> predicate) { return List.of(); }
        @Override public void gameEvent(Holder<GameEvent> kind, Vec3 position, GameEvent.Context context) {}
        @Override public void tickPrecipitation(BlockPos pos) { samples++; super.tickPrecipitation(pos); }
    }

    private static Field field(Class<?> owner, String name) throws Exception {
        var field = owner.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    private static <T> void readTag(Registry<T> registry, TagKey<T> tag, String file,
                                    Map<Holder.Reference<T>, List<TagKey<T>>> memberships) throws Exception {
        var resource = ClassLoader.getSystemResourceAsStream("data/minecraft/tags/" + file + ".json");
        try (var reader = new InputStreamReader(Objects.requireNonNull(resource), StandardCharsets.UTF_8)) {
            for (var entry : JsonParser.parseReader(reader).getAsJsonObject().getAsJsonArray("values")) {
                var key = Identifier.parse(entry.getAsString());
                var holder = registry.wrapAsHolder(Objects.requireNonNull(registry.getValue(key)));
                var reference = (Holder.Reference<T>) holder;
                memberships.computeIfAbsent(reference, ignored -> new ArrayList<>()).add(tag);
            }
        }
    }

    private static <T> void applyTags(Map<Holder.Reference<T>, List<TagKey<T>>> memberships) throws Exception {
        var bind = Holder.Reference.class.getDeclaredMethod("bindTags", Collection.class);
        bind.setAccessible(true);
        for (var entry : memberships.entrySet()) bind.invoke(entry.getKey(), entry.getValue());
    }

    private static Biome biome(float temp, boolean precipitation) {
        return new Biome.BiomeBuilder().hasPrecipitation(precipitation).temperature(temp).downfall(.5F)
            .specialEffects(new BiomeSpecialEffects.Builder().waterColor(0).build())
            .mobSpawnSettings(MobSpawnSettings.EMPTY).generationSettings(BiomeGenerationSettings.EMPTY).build();
    }

    private static Object test(World world, BlockState floor, BlockState top, boolean enclosed,
                               float temp, boolean wetBiome, boolean rain, int light, int maxSnow, float draw) {
        world.cells.clear();
        world.cells.put(FLOOR, floor);
        world.cells.put(SURFACE, top);
        if (enclosed) for (var dir : Direction.Plane.HORIZONTAL) world.cells.put(FLOOR.relative(dir), Blocks.WATER.defaultBlockState());
        world.blockLight = light;
        world.rules.set(GameRules.MAX_SNOW_ACCUMULATION_HEIGHT, maxSnow, null);
        world.climate = Holder.direct(biome(temp, wetBiome));
        world.rain = rain;
        world.draw.value = draw;
        world.tickPrecipitation(SURFACE);
        return List.of(Block.getId(floor), Block.getId(top), enclosed, temp, wetBiome, rain, light, maxSnow,
            Float.floatToRawIntBits(draw), Block.getId(world.getBlockState(FLOOR)), Block.getId(world.getBlockState(SURFACE)));
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var blockTags = new HashMap<Holder.Reference<Block>, List<TagKey<Block>>>();
        readTag(BuiltInRegistries.BLOCK, BlockTags.CANNOT_SUPPORT_SNOW_LAYER, "block/cannot_support_snow_layer", blockTags);
        readTag(BuiltInRegistries.BLOCK, BlockTags.SUPPORT_OVERRIDE_SNOW_LAYER, "block/support_override_snow_layer", blockTags);
        readTag(BuiltInRegistries.BLOCK, BlockTags.SNOW, "block/snow", blockTags);
        applyTags(blockTags);
        var fluidTags = new HashMap<Holder.Reference<Fluid>, List<TagKey<Fluid>>>();
        readTag(BuiltInRegistries.FLUID, FluidTags.WATER, "fluid/water", fluidTags);
        applyTags(fluidTags);
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        world.cells = new HashMap<>();
        world.draw = new Draw();
        world.rules = new GameRules(FeatureFlags.VANILLA_SET);
        field(Level.class, "random").set(world, world.draw);
        byte[] flags = new byte[Block.BLOCK_STATE_REGISTRY.size()];
        var layer = Blocks.SNOW.defaultBlockState();
        for (var state : Block.BLOCK_STATE_REGISTRY) {
            world.cells.put(FLOOR, state);
            int mask = layer.canSurvive(world, SURFACE) ? SUPPORT : 0;
            if (state.getFluidState().is(FluidTags.WATER)) mask |= WATER;
            if (state.is(BlockTags.SNOW)) mask |= SNOWY_TOP;
            flags[Block.getId(state)] = (byte) mask;
        }
        var rows = new ArrayList<Object>();
        var air = Blocks.AIR.defaultBlockState();
        for (var floor : List.of(Blocks.WATER.defaultBlockState(), Blocks.WATER.defaultBlockState().setValue(LiquidBlock.LEVEL, 2),
                Blocks.ICE.defaultBlockState(), Blocks.STONE.defaultBlockState(), Blocks.HONEY_BLOCK.defaultBlockState(),
                Blocks.MUD.defaultBlockState(), Blocks.CAULDRON.defaultBlockState()))
            for (boolean edge : new boolean[]{false,true}) for (boolean rain : new boolean[]{false,true})
                for (int light : new int[]{9,10}) rows.add(test(world, floor, air, edge, -.5F, true, rain, light, 1, .01F));
        for (int limit : new int[]{0,1,4,8}) for (int count = 0; count <= 8; count++) {
            var top = count == 0 ? air : layer.setValue(SnowLayerBlock.LAYERS, count);
            rows.add(test(world, Blocks.GRASS_BLOCK.defaultBlockState(), top, false, -.5F, true, true, 0, limit, .01F));
        }
        var fills = new ArrayList<BlockState>();
        fills.add(Blocks.CAULDRON.defaultBlockState());
        for (var block : List.of(Blocks.WATER_CAULDRON, Blocks.POWDER_SNOW_CAULDRON)) {
            for (int level = 1; level <= 3; level++) fills.add(block.defaultBlockState().setValue(LayeredCauldronBlock.LEVEL, level));
        }
        fills.add(Blocks.LAVA_CAULDRON.defaultBlockState());
        for (var floor : fills) for (float temp : new float[]{.8F,-.5F}) for (boolean wetBiome : new boolean[]{false,true}) {
            float threshold = temp > 0 ? .05F : .1F;
            for (float value : new float[]{Math.nextDown(threshold), threshold, Math.nextUp(threshold)}) {
                rows.add(test(world, floor, air, false, temp, wetBiome, true, 15, 0, value));
            }
        }
        var chunk = (LevelChunk) unsafe.allocateInstance(LevelChunk.class);
        field(ChunkAccess.class, "chunkPos").set(chunk, new ChunkPos(0, -1));
        field(ChunkAccess.class, "sections").set(chunk, new LevelChunkSection[0]);
        world.rain = false;
        var cadence = new ArrayList<Object>();
        for (int speed : new int[]{0,1,3,7}) for (int draw : new int[]{0,47}) {
            world.draw.integer = draw;
            world.draw.bounds.clear();
            world.samples = 0;
            world.tickChunk(chunk, speed);
            cadence.add(List.of(speed, draw, world.samples, List.copyOf(world.draw.bounds)));
        }
        var result = new LinkedHashMap<String, Object>();
        result.put("samples", rows);
        result.put("cadence", cadence);
        result.put("ice", Block.getId(Blocks.ICE.defaultBlockState()));
        result.put("snow", new int[]{Block.getId(layer), Block.getId(layer.setValue(SnowLayerBlock.LAYERS, 8))});
        result.put("snowy_blocks", List.of(Blocks.GRASS_BLOCK, Blocks.PODZOL, Blocks.MYCELIUM).stream()
            .map(block -> List.of(Block.getId(block.defaultBlockState().setValue(SnowyBlock.SNOWY, false)),
                                 Block.getId(block.defaultBlockState().setValue(SnowyBlock.SNOWY, true)))).toList());
        Files.write(Path.of(args[0], "native-precipitation-flags.bin"), flags);
        Files.writeString(Path.of(args[0], "native-precipitation.json"), new Gson().toJson(result));
    }
}
