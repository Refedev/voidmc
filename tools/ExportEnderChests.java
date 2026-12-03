/* Export personal chest placement, lid, screen and block entity wire data from 26.1. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.contents.TranslatableContents;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.game.ClientboundBlockEventPacket;
import net.minecraft.network.protocol.game.ClientboundOpenScreenPacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvent;
import net.minecraft.sounds.SoundSource;
import net.minecraft.stats.Stats;
import net.minecraft.util.RandomSource;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.inventory.MenuType;
import net.minecraft.world.inventory.PlayerEnderChestContainer;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.context.BlockPlaceContext;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.ChestBlock;
import net.minecraft.world.level.block.EnderChestBlock;
import net.minecraft.world.level.block.LiquidBlock;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.entity.EnderChestBlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.material.FluidState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

public final class ExportEnderChests {
    private static final BlockPos ORIGIN = new BlockPos(15, 64, -1);
    private static RegistryAccess registry;

    private static final class World extends ServerLevel {
        BlockState state;
        RandomSource rng;
        List<Object> sounds;
        List<ClientboundBlockEventPacket> lids;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos pos) { return state; }
        @Override public FluidState getFluidState(BlockPos pos) { return state.getFluidState(); }
        @Override public RandomSource getRandom() { return rng; }
        @Override public RegistryAccess registryAccess() { return registry; }
        @Override public void blockEvent(BlockPos pos, Block block, int event, int count) {
            lids.add(new ClientboundBlockEventPacket(pos, block, event, count));
        }
        @Override public void playSound(Entity except, double x, double y, double z, SoundEvent sound,
                                        SoundSource source, float volume, float pitch) {
            sounds.add(List.of(sound.location().toString(), source.ordinal(), volume, pitch, x, y, z));
        }
    }

    private static final class Placement extends BlockPlaceContext {
        private final Direction look;
        Placement(World world, Direction look, Direction face) {
            super(world, null, InteractionHand.MAIN_HAND, ItemStack.EMPTY,
                new BlockHitResult(Vec3.atCenterOf(ORIGIN), face, ORIGIN, false));
            this.look = look;
        }
        @Override public BlockPos getClickedPos() { return ORIGIN; }
        @Override public Direction getHorizontalDirection() { return look; }
    }

    private static Field field(Class<?> owner, String name) throws ReflectiveOperationException {
        Field field = owner.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    private static String wire(Consumer<RegistryFriendlyByteBuf> encode) {
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            encode.accept(buffer);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        var ender = (EnderChestBlock) Blocks.ENDER_CHEST;
        var unsafe = (sun.misc.Unsafe) field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var world = (World) unsafe.allocateInstance(World.class);
        world.rng = RandomSource.create(26);
        world.sounds = new ArrayList<>();
        world.lids = new ArrayList<>();

        var data = new LinkedHashMap<String, Object>();
        var type = Class.forName("net.minecraft.network.protocol.game.ClientboundLevelChunkPacketData$BlockEntityInfo");
        var create = type.getDeclaredMethod("create", BlockEntity.class);
        create.setAccessible(true);
        var rowCodec = (StreamCodec<RegistryFriendlyByteBuf, Object>) field(type, "STREAM_CODEC").get(null);
        var rows = new LinkedHashMap<String, Object>();
        for (var block : BuiltInRegistries.BLOCK) {
            if (!(block instanceof ChestBlock) && block != ender) continue;
            var state = block.defaultBlockState();
            var entity = block == ender ? ender.newBlockEntity(ORIGIN, state)
                : ((ChestBlock) block).newBlockEntity(ORIGIN, state);
            entity.setLevel(world);
            var row = create.invoke(null, entity);
            String name = BuiltInRegistries.BLOCK.getKey(block).getPath();
            rows.put(name, Map.of("block_id", BuiltInRegistries.BLOCK.getId(block),
                "type_id", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(entity.getType()),
                "row_hex", wire(buf -> rowCodec.encode(buf, row))));
        }
        data.put("rows", rows);
        var state = ender.defaultBlockState();
        var entity = ender.newBlockEntity(ORIGIN, state);
        var counter = field(EnderChestBlockEntity.class, "openersCounter").get(entity);
        for (var name : List.of("onOpen", "onClose")) {
            var method = counter.getClass().getDeclaredMethod(name, Level.class, BlockPos.class, BlockState.class);
            method.setAccessible(true);
            method.invoke(counter, world, ORIGIN, state);
        }
        var countChanged = counter.getClass().getDeclaredMethod(
            "openerCountChanged", Level.class, BlockPos.class, BlockState.class, int.class, int.class);
        countChanged.setAccessible(true);
        var counts = List.of(1, 2, 1, 0, 255);
        int before = 0;
        for (int count : counts) {
            countChanged.invoke(counter, world, ORIGIN, state, before, count);
            before = count;
        }
        var protocol = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        var lids = new ArrayList<>();
        for (var packet : world.lids) lids.add(wire(buf -> protocol.encode(buf, packet)));
        data.put("sounds", world.sounds);
        data.put("counts", counts);
        data.put("lids", lids);
        data.put("lid_event", world.lids.getFirst().getB0());
        var title = (Component) field(EnderChestBlock.class, "CONTAINER_TITLE").get(null);
        data.put("title", ((TranslatableContents) title.getContents()).getKey());
        data.put("size", new PlayerEnderChestContainer().getContainerSize());
        data.put("statistic", Stats.OPEN_ENDERCHEST.getPath());
        var screen = new ClientboundOpenScreenPacket(3, MenuType.GENERIC_9x3, title);
        data.put("screen", wire(buf -> protocol.encode(buf, screen)));
        var placement = new ArrayList<>();
        for (var look : Direction.Plane.HORIZONTAL) {
            for (var face : List.of(Direction.UP, Direction.EAST)) {
                for (var target : List.of(Blocks.AIR.defaultBlockState(), Blocks.WATER.defaultBlockState(),
                        Blocks.WATER.defaultBlockState().setValue(LiquidBlock.LEVEL, 1), Blocks.LAVA.defaultBlockState())) {
                    world.state = target;
                    var placed = ender.getStateForPlacement(new Placement(world, look, face));
                    placement.add(List.of(look.getSerializedName(), face.get3DDataValue(),
                        Block.getId(target), Block.getId(placed)));
                }
            }
        }
        data.put("placement", placement);
        var obstructed = new ArrayList<>();
        for (var cover : List.of(Blocks.AIR, Blocks.STONE, Blocks.GLASS, Blocks.OAK_LEAVES,
                                 Blocks.OAK_SLAB, Blocks.OBSIDIAN)) {
            world.state = cover.defaultBlockState();
            obstructed.add(List.of(Block.getId(world.state), world.state.isRedstoneConductor(world, ORIGIN.above())));
        }
        data.put("obstructed", obstructed);
        Files.writeString(Path.of(args[0]).resolve("native-ender-chests.json"), new Gson().toJson(data));
    }
}
