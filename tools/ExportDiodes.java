/* Run against the Java 26.1 runtime to export diode timing and signal cases. */
import com.google.gson.Gson;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.BitSet;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.flag.FeatureFlagSet;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.entity.BlockEntityType;
import net.minecraft.world.level.block.entity.ComparatorBlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.ComparatorMode;
import net.minecraft.world.level.redstone.Orientation;
import net.minecraft.world.ticks.LevelTicks;
import net.minecraft.world.ticks.TickPriority;
import net.minecraft.util.RandomSource;

public final class ExportDiodes {
    private static final BlockPos ORIGIN = new BlockPos(1, 64, -1);

    private static final class ProbeLevel extends ServerLevel {
        Map<BlockPos, BlockState> cells;
        List<List<Object>> scheduled;
        LevelTicks<Block> ticks;
        ComparatorBlockEntity comparator;

        ProbeLevel() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos pos) {
            return cells.getOrDefault(pos, Blocks.AIR.defaultBlockState());
        }
        @Override public BlockEntity getBlockEntity(BlockPos pos) {
            return comparator != null && comparator.getBlockPos().equals(pos) ? comparator : null;
        }
        @Override public boolean setBlock(BlockPos pos, BlockState state, int flags) {
            return cells.put(pos.immutable(), state) != state;
        }
        @Override public FeatureFlagSet enabledFeatures() { return FeatureFlags.DEFAULT_FLAGS; }
        @Override public LevelTicks<Block> getBlockTicks() { return ticks; }
        @Override public void scheduleTick(BlockPos pos, Block block, int delay) {
            scheduleTick(pos, block, delay, TickPriority.NORMAL);
        }
        @Override public void scheduleTick(BlockPos pos, Block block, int delay, TickPriority priority) {
            if (!ORIGIN.equals(pos)) throw new AssertionError(pos);
            scheduled.add(List.of(delay, priority.getValue()));
        }
        @Override public void neighborChanged(BlockPos pos, Block block, Orientation orientation) {}
        @Override public void updateNeighborsAtExceptFromFacing(BlockPos pos, Block block, Direction dir, Orientation o) {}
    }

    private static Method method(Class<?> owner, String name, Class<?>... parameters) throws Exception {
        var method = owner.getDeclaredMethod(name, parameters);
        method.setAccessible(true);
        return method;
    }

    private static BlockState diode(Block kind, Direction rear, boolean powered) {
        return kind.defaultBlockState().setValue(DiodeBlock.FACING, rear).setValue(DiodeBlock.POWERED, powered);
    }

    private static BlockState wire(int level) {
        return Blocks.REDSTONE_WIRE.defaultBlockState().setValue(RedStoneWireBlock.POWER, level);
    }

    private static Map<String,Object> electronics(ProbeLevel level) throws Exception {
        var result = new LinkedHashMap<String,Object>();
        var repeater = (RepeaterBlock)Blocks.REPEATER;
        var comparator = (ComparatorBlock)Blocks.COMPARATOR;
        var delay = method(RepeaterBlock.class, "getDelay", BlockState.class);
        var check = method(DiodeBlock.class, "checkTickOnNeighbor", Level.class, BlockPos.class, BlockState.class);
        var tick = method(DiodeBlock.class, "tick", BlockState.class, ServerLevel.class, BlockPos.class, RandomSource.class);
        var compare = method(ComparatorBlock.class, "calculateOutputSignal", Level.class, BlockPos.class, BlockState.class);
        var compareOn = method(ComparatorBlock.class, "shouldTurnOn", Level.class, BlockPos.class, BlockState.class);

        var repeaters = new ArrayList<List<Object>>();
        for (var state : repeater.getStateDefinition().getPossibleStates()) {
            var weak = new ArrayList<Integer>();
            var direct = new ArrayList<Integer>();
            for (var face : Direction.values()) {
                weak.add(state.getSignal(level, ORIGIN, face));
                direct.add(state.getDirectSignal(level, ORIGIN, face));
            }
            repeaters.add(List.of(Block.getId(state), delay.invoke(repeater, state), weak, direct));
        }
        result.put("repeater_states", repeaters);

        var flat = diode(repeater, Direction.NORTH, false);
        var lockCases = new ArrayList<List<Object>>();
        for (var kind : List.of(Blocks.REPEATER, Blocks.COMPARATOR, Blocks.REDSTONE_BLOCK)) {
            for (var toward : List.of(Direction.EAST, Direction.WEST, Direction.NORTH)) {
                BlockState side = kind == Blocks.REDSTONE_BLOCK ? kind.defaultBlockState() : diode(kind, toward, true);
                level.cells.clear();
                level.cells.put(ORIGIN.east(), side);
                level.comparator = kind == Blocks.COMPARATOR ? new ComparatorBlockEntity(ORIGIN.east(), side) : null;
                if (level.comparator != null) level.comparator.setOutputSignal(7);
                lockCases.add(List.of(Block.getId(side), repeater.isLocked(level, ORIGIN, flat)));
            }
        }
        result.put("lock_cases", lockCases);

        level.cells.clear();
        level.cells.put(ORIGIN, flat);
        level.cells.put(ORIGIN.north(), Blocks.REDSTONE_BLOCK.defaultBlockState());
        check.invoke(repeater, level, ORIGIN, flat);
        var rise = List.copyOf(level.scheduled);
        level.scheduled.clear();
        level.cells.remove(ORIGIN.north());
        tick.invoke(repeater, flat, level, ORIGIN, RandomSource.create(1));
        var fall = List.copyOf(level.scheduled);
        var on = level.getBlockState(ORIGIN);
        level.scheduled.clear();
        tick.invoke(repeater, on, level, ORIGIN, RandomSource.create(1));
        result.put("short_pulse", List.of(rise, Block.getId(on), fall, Block.getId(level.getBlockState(ORIGIN))));

        var compareCases = new ArrayList<List<Object>>();
        for (var mode : ComparatorMode.values()) {
            var state = diode(comparator, Direction.NORTH, false).setValue(ComparatorBlock.MODE, mode);
            for (int rear = 0; rear < 16; rear++) for (int side = 0; side < 16; side++) {
                level.cells.put(ORIGIN.north(), wire(rear));
                level.cells.put(ORIGIN.east(), wire(side));
                compareCases.add(List.of(mode.getSerializedName(), rear, side,
                    compare.invoke(comparator, level, ORIGIN, state), compareOn.invoke(comparator, level, ORIGIN, state)));
            }
        }
        result.put("compare_cases", compareCases);
        result.put("comparator_entity", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.COMPARATOR));
        result.put("comparator_sound", BuiltInRegistries.SOUND_EVENT.getKey(SoundEvents.COMPARATOR_CLICK).getPath());
        return result;
    }

    private static List<List<Object>> storageSignals() {
        var cases = new ArrayList<List<Object>>();
        var options = List.<Item>of(Items.IRON_INGOT, Items.SNOWBALL, Items.DIAMOND_PICKAXE);
        for (int size : new int[]{3, 5, 27, 54}) for (int sample = 0; sample < 18; sample++) {
            var storage = new SimpleContainer(size);
            var slots = new ArrayList<List<Integer>>();
            for (int i=0; i<size; i++) {
                Item item = options.get((i + sample) % options.size());
                var stack = new ItemStack(item);
                int count = sample == 17 ? stack.getMaxStackSize() : (i * 23 + sample * 11) % (stack.getMaxStackSize() + 1);
                if (sample == 0 || (sample == 1 && i > 0)) count = 0;
                if (count != 0) {
                    stack.setCount(count);
                    storage.setItem(i, stack);
                    slots.add(List.of(BuiltInRegistries.ITEM.getId(item), count));
                }
            }
            cases.add(List.of(size, slots, AbstractContainerMenu.getRedstoneSignalFromContainer(storage)));
        }
        return cases;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        var level = (ProbeLevel)((sun.misc.Unsafe)field.get(null)).allocateInstance(ProbeLevel.class);
        level.cells = new HashMap<>();
        level.scheduled = new ArrayList<>();
        level.ticks = new LevelTicks<>(ignored -> true);
        var output = Path.of(args[0]);
        var result = electronics(level);
        result.put("storage_cases", storageSignals());
        var analog = new ArrayList<List<Integer>>();
        var analogBlocks = new ArrayList<>(List.of(Blocks.CAKE, Blocks.CAULDRON, Blocks.WATER_CAULDRON,
                Blocks.LAVA_CAULDRON, Blocks.POWDER_SNOW_CAULDRON, Blocks.COMPOSTER, Blocks.BEE_NEST,
                Blocks.BEEHIVE, Blocks.RESPAWN_ANCHOR));
        for (var block : BuiltInRegistries.BLOCK) if (block instanceof CandleCakeBlock) analogBlocks.add(block);
        for (var block : analogBlocks) {
            for (var state : block.getStateDefinition().getPossibleStates()) {
                if (!state.hasAnalogOutputSignal()) continue;
                analog.add(List.of(Block.getId(state), state.getAnalogOutputSignal(level, ORIGIN, Direction.NORTH)));
            }
        }
        var rigid = new BitSet();
        for (var state : Block.BLOCK_STATE_REGISTRY) {
            if (state.isFaceSturdy(EmptyBlockGetter.INSTANCE, ORIGIN, Direction.UP, SupportType.RIGID)) {
                rigid.set(Block.getId(state));
            }
        }
        Files.write(output.resolve("diode_support.bin"), java.util.Arrays.copyOf(rigid.toByteArray(),
            (Block.BLOCK_STATE_REGISTRY.size() + 7) / 8));
        result.put("static_analog", analog);
        Files.writeString(output.resolve("diodes-native.json"), new Gson().toJson(result) + "\n");
    }
}
