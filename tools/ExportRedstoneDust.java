/* Query the installed Java 26.1 wire block and default wire evaluator. */
import com.google.gson.Gson;
import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.*;
import net.minecraft.world.level.redstone.DefaultRedstoneWireEvaluator;

public class ExportRedstoneDust {
    private static final Direction[] SIDES = {Direction.NORTH, Direction.SOUTH, Direction.WEST, Direction.EAST};
    private static final BlockPos CENTER = new BlockPos(0, 64, 0);
    private final RedStoneWireBlock wire = (RedStoneWireBlock) Blocks.REDSTONE_WIRE;
    private final DefaultRedstoneWireEvaluator evaluator = new DefaultRedstoneWireEvaluator(wire);
    private final Method shape, strength, support, connect;
    private final BlockState dot, cross;
    private final World world;
    private final List<Object> samples = new ArrayList<>(), circuits = new ArrayList<>();

    private static final class World extends ServerLevel {
        Map<BlockPos, BlockState> cells;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos pos) {
            return cells.getOrDefault(pos, (pos.getY() == 63 ? Blocks.STONE : Blocks.AIR).defaultBlockState());
        }
    }

    private static Method method(Class<?> owner, String name, Class<?>... arguments) throws Exception {
        var result = owner.getDeclaredMethod(name, arguments);
        result.setAccessible(true);
        return result;
    }

    private ExportRedstoneDust() throws Exception {
        shape = method(RedStoneWireBlock.class, "getConnectionState", BlockGetter.class, BlockState.class, BlockPos.class);
        support = method(RedStoneWireBlock.class, "canSurviveOn", BlockGetter.class, BlockPos.class, BlockState.class);
        connect = method(RedStoneWireBlock.class, "shouldConnectTo", BlockState.class, Direction.class);
        strength = method(DefaultRedstoneWireEvaluator.class, "calculateTargetStrength", Level.class, BlockPos.class);
        var field = RedStoneWireBlock.class.getDeclaredField("crossState");
        field.setAccessible(true);
        dot = wire.defaultBlockState();
        cross = (BlockState) field.get(wire);
        // The fixture supplies only block reads. It never starts a server or opens a save.
        var access = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        access.setAccessible(true);
        world = (World) ((sun.misc.Unsafe) access.get(null)).allocateInstance(World.class);
        world.cells = new LinkedHashMap<>();
    }

    private static List<Integer> cell(BlockPos p, BlockState s) {
        return List.of(p.getX(), p.getY(), p.getZ(), Block.getId(s));
    }

    private List<List<Integer>> cells() {
        return world.cells.entrySet().stream().map(e -> cell(e.getKey(), e.getValue())).toList();
    }

    private void sample(String name, BlockState start) throws Exception {
        world.cells.put(CENTER, start);
        var result = (BlockState) shape.invoke(wire, world, start, CENTER);
        var signal = Arrays.stream(Direction.values()).map(d -> start.getSignal(world, CENTER, d)).toList();
        var direct = Arrays.stream(Direction.values()).map(d -> start.getDirectSignal(world, CENTER, d)).toList();
        if (!signal.equals(direct)) throw new AssertionError(name);
        samples.add(List.of(name, cells(), Block.getId(result), strength.invoke(evaluator, world, CENTER), signal));
    }

    private void geometry() throws Exception {
        for (int mask = 0; mask < 16; mask++) {
            world.cells.clear();
            for (int i = 0; i < 4; i++) if ((mask & (1 << i)) != 0)
                world.cells.put(CENTER.relative(SIDES[i]), dot.setValue(RedStoneWireBlock.POWER, 11));
            sample("dot-" + mask, dot.setValue(RedStoneWireBlock.POWER, 9));
            sample("cross-" + mask, cross.setValue(RedStoneWireBlock.POWER, 9));
        }
        for (var d : SIDES) {
            for (var block : List.of(Blocks.STONE, Blocks.GLASS, Blocks.GLOWSTONE, Blocks.HOPPER, Blocks.OAK_FENCE,
                    Blocks.OAK_TRAPDOOR, Blocks.OAK_SLAB, Blocks.REDSTONE_BLOCK, Blocks.REPEATER, Blocks.OBSERVER)) {
                for (boolean roof : List.of(false, true)) {
                    world.cells.clear();
                    var point = CENTER.relative(d);
                    world.cells.put(point, block.defaultBlockState());
                    world.cells.put(point.above(), dot.setValue(RedStoneWireBlock.POWER, 13));
                    world.cells.put(point.below(), dot.setValue(RedStoneWireBlock.POWER, 6));
                    if (roof) world.cells.put(CENTER.above(), Blocks.STONE.defaultBlockState());
                    sample(d.getName() + "-" + BuiltInRegistries.BLOCK.getKey(block).getPath() + "-" + roof,
                           cross.setValue(RedStoneWireBlock.POWER, 7));
                }
            }
        }
    }

    private void settle() throws Exception {
        for (int pass = 0; pass < 96; pass++) {
            boolean changed = false;
            for (var entry : world.cells.entrySet()) {
                var state = entry.getValue();
                if (!state.is(wire)) continue;
                var p = entry.getKey();
                var shaped = (BlockState) shape.invoke(wire, world, state, p);
                var next = shaped.setValue(RedStoneWireBlock.POWER, (int) strength.invoke(evaluator, world, p));
                if (next != state) { entry.setValue(next); changed = true; }
            }
            if (!changed) return;
        }
        throw new IllegalStateException("native circuit did not settle");
    }

    private void record(List<Object> phases, List<List<Integer>> edits, List<BlockPos> observed) throws Exception {
        for (var edit : edits) {
            world.cells.put(new BlockPos(edit.get(0), edit.get(1), edit.get(2)), Block.stateById(edit.get(3)));
        }
        settle();
        var outputs = observed.stream().map(pos -> List.of(
            pos.getX(), pos.getY(), pos.getZ(), world.getBestNeighborSignal(pos))).toList();
        var wires = world.cells.entrySet().stream().filter(e -> e.getValue().is(wire))
            .map(e -> cell(e.getKey(), e.getValue())).toList();
        phases.add(List.of(edits, wires, outputs));
    }

    private void circuits() throws Exception {
        var power = Blocks.REDSTONE_BLOCK.defaultBlockState();
        var air = Blocks.AIR.defaultBlockState();
        for (var layout : List.of("line", "loop", "stairs")) {
            world.cells.clear();
            var edits = new ArrayList<List<Integer>>();
            for (int x = -15; x <= 3; x++) edits.add(cell(CENTER.offset(x, 0, 0), cross));
            if (layout.equals("loop")) {
                for (int x = -8; x <= 0; x++) edits.add(cell(CENTER.offset(x, 0, 2), cross));
                for (int x : List.of(-8, 0)) edits.add(cell(CENTER.offset(x, 0, 1), cross));
            }
            if (layout.equals("stairs")) {
                for (int x = -7; x <= -4; x++) {
                    edits.add(cell(CENTER.offset(x, 0, 0), Blocks.STONE.defaultBlockState()));
                    edits.add(cell(CENTER.offset(x, 1, 0), cross));
                }
            }
            var a = CENTER.offset(-16, 0, 0);
            var b = CENTER.offset(4, 0, 0);
            var taps = List.of(CENTER.offset(-6, -1, 0), CENTER.offset(3, 0, 1), CENTER.offset(4, 0, 0));
            var phases = new ArrayList<Object>();
            edits.add(cell(a, power));
            record(phases, edits, taps);
            record(phases, List.of(cell(b, power)), taps);
            record(phases, List.of(cell(a, air)), taps);
            record(phases, List.of(cell(CENTER.offset(1, 0, 0), air)), taps);
            record(phases, List.of(cell(b, air)), taps);
            circuits.add(List.of(layout, phases));
        }
    }

    private void export(Path path) throws Exception {
        int count = Block.BLOCK_STATE_REGISTRY.size();
        var traits = ByteBuffer.allocate(count * 2).order(ByteOrder.LITTLE_ENDIAN);
        for (int id = 0; id < count; id++) {
            var state = Block.stateById(id);
            boolean floor = (boolean) support.invoke(wire, EmptyBlockGetter.INSTANCE, CENTER, state);
            int bits = (floor ? 1 : 0) | (floor || state.getBlock() instanceof TrapDoorBlock ? 2 : 0);
            if ((boolean) connect.invoke(null, state, null) != state.is(wire)) throw new AssertionError(id);
            for (int i = 0; i < SIDES.length; i++) {
                if ((boolean) connect.invoke(null, state, SIDES[i])) bits |= 1 << (2 + i);
                if (state.isFaceSturdy(EmptyBlockGetter.INSTANCE, CENTER, SIDES[i])) bits |= 1 << (6 + i);
            }
            traits.putShort((short) bits);
        }
        var codes = new ArrayList<Integer>();
        var all = wire.getStateDefinition().getPossibleStates().stream().sorted(Comparator.comparingInt(Block::getId)).toList();
        for (var state : all) {
            int code = state.getValue(RedStoneWireBlock.POWER) << 4;
            for (int i = 0; i < SIDES.length; i++) {
                if (state.getValue(RedStoneWireBlock.PROPERTY_BY_DIRECTION.get(SIDES[i])).isConnected()) code |= 1 << i;
            }
            codes.add(code);
        }
        geometry();
        circuits();
        if (((BlockItem) Items.REDSTONE).getBlock() != wire) throw new AssertionError("wire item");
        var output = new LinkedHashMap<String, Object>();
        output.put("item", BuiltInRegistries.ITEM.getId(Items.REDSTONE));
        output.put("range", List.of(Block.getId(all.getFirst()), Block.getId(all.getLast())));
        output.put("basis", List.of(Block.getId(dot), Block.getId(cross)));
        output.put("codes", codes);
        output.put("samples", samples);
        output.put("circuits", circuits);
        Files.write(path.resolve("native-dust-traits.bin"), traits.array());
        Files.writeString(path.resolve("native-dust.json"), new Gson().toJson(output));
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        new ExportRedstoneDust().export(Path.of(args[0]));
    }
}
