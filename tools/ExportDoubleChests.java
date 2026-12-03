/* Read placement, pairing and lid packet bytes using the installed 26.1 classes. */
import com.google.gson.Gson;
import com.google.gson.JsonParser;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.io.InputStreamReader;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Consumer;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundBlockEventPacket;
import net.minecraft.network.protocol.game.GameProtocols;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.BlockTags;
import net.minecraft.util.RandomSource;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.context.BlockPlaceContext;
import net.minecraft.world.level.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.entity.ChestBlockEntity;
import net.minecraft.world.level.block.entity.ContainerOpenersCounter;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.ChestType;
import net.minecraft.world.level.material.Fluid;
import net.minecraft.world.level.material.FluidState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

public final class ExportDoubleChests {
    private static final BlockPos CENTER = new BlockPos(15, 64, -1);
    private static final Direction[] HORIZONTAL = {Direction.NORTH, Direction.SOUTH, Direction.WEST, Direction.EAST};
    private final Map<String, ChestBlock> chests = new LinkedHashMap<>();
    private final World world;
    private final RegistryAccess registry = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);

    private static final class World extends ServerLevel {
        Map<BlockPos, BlockState> states;
        BlockEntity entity;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos pos) {
            return states.getOrDefault(pos, Blocks.AIR.defaultBlockState());
        }
        @Override public FluidState getFluidState(BlockPos pos) { return getBlockState(pos).getFluidState(); }
        @Override public BlockEntity getBlockEntity(BlockPos pos) { return CENTER.equals(pos) ? entity : null; }
        @Override public void scheduleTick(BlockPos pos, Fluid fluid, int delay) {}
    }

    private static final class Place extends BlockPlaceContext {
        private final Direction direction;
        private final boolean sneak;
        Place(World world, Direction look, Direction face, boolean sneak) {
            super(world, null, InteractionHand.MAIN_HAND, ItemStack.EMPTY,
                new BlockHitResult(Vec3.atCenterOf(CENTER), face, CENTER, false));
            this.direction = look;
            this.sneak = sneak;
        }
        @Override public BlockPos getClickedPos() { return CENTER; }
        @Override public Direction getHorizontalDirection() { return direction; }
        @Override public boolean isSecondaryUseActive() { return sneak; }
    }

    private ExportDoubleChests() throws Exception {
        Field field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        world = (World) ((sun.misc.Unsafe) field.get(null)).allocateInstance(World.class);
        world.states = new HashMap<>();
        var tag = BlockTags.COPPER_CHESTS;
        var bind = Holder.Reference.class.getDeclaredMethod("bindTags", Collection.class);
        bind.setAccessible(true);
        try (var input = new InputStreamReader(Objects.requireNonNull(ExportDoubleChests.class.getClassLoader()
                .getResourceAsStream("data/minecraft/tags/block/" + tag.location().getPath() + ".json")), StandardCharsets.UTF_8)) {
            for (var element : JsonParser.parseReader(input).getAsJsonObject().getAsJsonArray("values")) {
                var block = BuiltInRegistries.BLOCK.getValue(Identifier.parse(element.getAsString()));
                bind.invoke(BuiltInRegistries.BLOCK.wrapAsHolder(block), List.of(tag));
            }
        }
        for (var block : BuiltInRegistries.BLOCK) {
            if (block instanceof ChestBlock chest) chests.put(BuiltInRegistries.BLOCK.getKey(chest).getPath(), chest);
        }
    }

    private String wire(Consumer<RegistryFriendlyByteBuf> encode) {
        var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), registry);
        try {
            encode.accept(buf);
            return ByteBufUtil.hexDump(buf);
        } finally {
            buf.release();
        }
    }

    private List<Object> place(ChestBlock item, Direction look, Direction face, boolean sneak,
                               BlockState wet, Direction side, BlockState neighbor) {
        world.states.clear();
        BlockPos partner = CENTER.relative(side);
        world.states.put(partner, neighbor);
        world.states.put(CENTER, wet);
        var next = item.getStateForPlacement(new Place(world, look, face, sneak));
        world.states.put(CENTER, next);
        var updated = neighbor.updateShape(world, world, partner, side.getOpposite(), CENTER, next, RandomSource.create(0));
        if (next.getValue(ChestBlock.TYPE) != ChestType.SINGLE) {
            world.states.put(partner, updated);
            next = next.updateShape(world, world, CENTER, side, partner, updated, RandomSource.create(0));
        }
        return List.of(BuiltInRegistries.BLOCK.getKey(item).getPath(), look.getName(), face.get3DDataValue(), sneak,
            Block.getId(wet), side.get3DDataValue(), Block.getId(neighbor), Block.getId(next), Block.getId(updated));
    }

    private void export(Path destination) throws Exception {
        var data = new LinkedHashMap<String, Object>();
        var rows = new LinkedHashMap<String, Object>();
        var frames = new ArrayList<Object>();
        var scenario = new ArrayList<Object>();
        var connection = GameProtocols.CLIENTBOUND_TEMPLATE.bind(RegistryFriendlyByteBuf.decorator(registry)).codec();
        BlockPos near = new BlockPos(-17, -32, 34);
        var air = Blocks.AIR.defaultBlockState();
        var water = Blocks.WATER.defaultBlockState();
        var eventField = ChestBlockEntity.class.getDeclaredField("EVENT_SET_OPEN_COUNT");
        eventField.setAccessible(true);
        int lidEvent = eventField.getInt(null);
        for (var entry : chests.entrySet()) {
            var block = entry.getValue();
            var name = entry.getKey();
            var methods = new LinkedHashMap<String, Object>();
            methods.put("id", BuiltInRegistries.BLOCK.getId(block));
            methods.put("default", Block.getId(block.defaultBlockState()));
            methods.put("connects", chests.entrySet().stream()
                .filter(other -> block.chestCanConnectTo(other.getValue().defaultBlockState()))
                .map(Map.Entry::getKey).toList());
            methods.put("sounds", List.of(block.getCloseChestSound().location().toString(),
                block.getOpenChestSound().location().toString()));
            rows.put(name, methods);
            for (int count : new int[] {0, 1, 2, 15}) {
                var packet = new ClientboundBlockEventPacket(near, block, lidEvent, count);
                frames.add(List.of(name, count, wire(buf -> ClientboundBlockEventPacket.STREAM_CODEC.encode(buf, packet)),
                    wire(buf -> connection.encode(buf, packet))));
            }
            for (var other : chests.values()) {
                for (var face : List.of(Direction.UP, Direction.EAST)) {
                    var neighbor = other.defaultBlockState().setValue(ChestBlock.FACING, Direction.NORTH);
                    scenario.add(place(block, Direction.SOUTH, face, face == Direction.EAST, water, Direction.WEST, neighbor));
                }
            }
        }
        for (var facing : HORIZONTAL) {
            for (var side : HORIZONTAL) {
                var neighbor = Blocks.CHEST.defaultBlockState().setValue(ChestBlock.FACING, facing);
                for (boolean sneak : List.of(false, true)) {
                    for (var face : List.of(Direction.UP, side.getOpposite())) {
                        scenario.add(place((ChestBlock) Blocks.CHEST, facing.getOpposite(), face, sneak, air, side, neighbor));
                    }
                }
            }
        }
        var firstType = Arrays.stream(ChestType.values()).filter(type -> ChestBlock.getBlockType(
            Blocks.CHEST.defaultBlockState().setValue(ChestBlock.TYPE, type)) == DoubleBlockCombiner.BlockType.FIRST)
            .findFirst().orElseThrow();
        data.put("leading_type", firstType.getSerializedName());
        data.put("block_event", lidEvent);
        data.put("position", List.of(near.getX(), near.getY(), near.getZ()));
        data.put("blocks", rows);
        data.put("frames", frames);
        data.put("placements", scenario);
        data.put("trapped_levels", trappedSignals());
        Files.writeString(destination.resolve("native-double-chests.json"), new Gson().toJson(data));
    }

    private List<Object> trappedSignals() throws Exception {
        var chest = (ChestBlock) Blocks.TRAPPED_CHEST;
        var state = chest.defaultBlockState();
        world.states.clear();
        world.states.put(CENTER, state);
        world.entity = chest.newBlockEntity(CENTER, state);
        var counter = ChestBlockEntity.class.getDeclaredField("openersCounter");
        counter.setAccessible(true);
        var level = ContainerOpenersCounter.class.getDeclaredField("openCount");
        level.setAccessible(true);
        var rows = new ArrayList<Object>();
        for (int count : new int[] {0, 1, 2, 14, 15, 16, 300}) {
            level.setInt(counter.get(world.entity), count);
            var weak = Arrays.stream(Direction.values()).map(dir -> state.getSignal(world, CENTER, dir)).toList();
            var strong = Arrays.stream(Direction.values()).map(dir -> state.getDirectSignal(world, CENTER, dir)).toList();
            rows.add(List.of(count, weak, strong));
        }
        return rows;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        new ExportDoubleChests().export(Path.of(args[0]));
    }
}
