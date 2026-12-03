/* Exact 26.1 signal state IDs and native button/plate timing. */
import com.google.gson.Gson;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.sounds.SoundEvent;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockSetType;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.phys.AABB;

public class ExportRedstone {
    private static List<Double> coordinates(AABB box) {
        return List.of(box.minX, box.minY, box.minZ, box.maxX, box.maxY, box.maxZ);
    }

    private static String sound(SoundEvent event) {
        return BuiltInRegistries.SOUND_EVENT.getKey(event).toString();
    }

    private static int[] signals(BlockState state, boolean strong) {
        var world = EmptyBlockGetter.INSTANCE;
        return Arrays.stream(Direction.values()).mapToInt(side ->
            strong ? state.getDirectSignal(world, BlockPos.ZERO, side) : state.getSignal(world, BlockPos.ZERO, side)
        ).toArray();
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var buttonTicks = ButtonBlock.class.getDeclaredField("ticksToStayPressed");
        buttonTicks.setAccessible(true);
        var buttonType = ButtonBlock.class.getDeclaredField("type");
        buttonType.setAccessible(true);
        var delay = BasePressurePlateBlock.class.getDeclaredMethod("getPressedTime");
        delay.setAccessible(true);
        var touch = BasePressurePlateBlock.class.getDeclaredField("TOUCH_AABB");
        touch.setAccessible(true);
        var plateType = BasePressurePlateBlock.class.getDeclaredField("type");
        plateType.setAccessible(true);
        var plateMax = WeightedPressurePlateBlock.class.getDeclaredField("maxWeight");
        plateMax.setAccessible(true);
        var box = (AABB) touch.get(null);
        var data = new LinkedHashMap<String, Object>();
        data.put("faces", Arrays.stream(Direction.values()).map(Direction::getName).toList());
        data.put("touch_box", coordinates(box));
        var lamp = Blocks.REDSTONE_LAMP.defaultBlockState();
        data.put("lamp", List.of(Block.getId(lamp), Block.getId(lamp.setValue(BlockStateProperties.LIT, true))));
        var powerBlock = Blocks.REDSTONE_BLOCK.defaultBlockState();
        data.put("power_block", List.of(Block.getId(powerBlock), signals(powerBlock, false), signals(powerBlock, true)));
        data.put("lever_sound", sound(SoundEvents.LEVER_CLICK));
        var receivers = new LinkedHashMap<String, String>();
        var controls = new ArrayList<Map<String, Object>>();
        for (var block : BuiltInRegistries.BLOCK) {
            var name = BuiltInRegistries.BLOCK.getKey(block).toString();
            if (block instanceof DoorBlock) receivers.put(name, "door");
            if (block instanceof TrapDoorBlock) receivers.put(name, "trapdoor");
            if (block instanceof FenceGateBlock) receivers.put(name, "gate");
            if (!(block instanceof LeverBlock || block instanceof ButtonBlock || block instanceof BasePressurePlateBlock)) {
                continue;
            }
            var row = new LinkedHashMap<String, Object>();
            row.put("name", name);
            row.put("type", block.getClass().getSimpleName());
            if (block instanceof ButtonBlock button) {
                row.put("ticks", buttonTicks.getInt(button));
                var type = (BlockSetType) buttonType.get(button);
                row.put("arrows", type.canButtonBeActivatedByArrows());
                row.put("sounds", List.of(sound(type.buttonClickOff()), sound(type.buttonClickOn())));
            } else if (block instanceof BasePressurePlateBlock plate) {
                row.put("ticks", delay.invoke(plate));
                var type = (BlockSetType) plateType.get(plate);
                row.put("sensitivity", type.pressurePlateSensitivity().name());
                row.put("max_weight", block instanceof WeightedPressurePlateBlock ? plateMax.getInt(plate) : 0);
                row.put("sounds", List.of(sound(type.pressurePlateClickOff()), sound(type.pressurePlateClickOn())));
            }
            var states = new ArrayList<Object>();
            for (var state : block.getStateDefinition().getPossibleStates()) {
                var values = new ArrayList<Object>(List.of(Block.getId(state), signals(state, false), signals(state, true)));
                if (block instanceof ButtonBlock) {
                    values.add(coordinates(state.getShape(EmptyBlockGetter.INSTANCE, BlockPos.ZERO).bounds()));
                }
                states.add(values);
            }
            row.put("states", states);
            controls.add(row);
        }
        data.put("controls", controls);
        data.put("receivers", receivers);
        int count = Block.BLOCK_STATE_REGISTRY.size();
        byte[] conductors = new byte[(count + 7) / 8];
        byte[] plateSupport = new byte[conductors.length];
        var world = EmptyBlockGetter.INSTANCE;
        for (int id = 0; id < count; id++) {
            var state = Block.stateById(id);
            if (state.isRedstoneConductor(world, BlockPos.ZERO)) {
                conductors[id >> 3] |= (byte)(1 << (id & 7));
            }
            if (state.isFaceSturdy(world, BlockPos.ZERO, Direction.UP, SupportType.RIGID)
                    || state.isFaceSturdy(world, BlockPos.ZERO, Direction.UP, SupportType.CENTER)) {
                plateSupport[id >> 3] |= (byte)(1 << (id & 7));
            }
        }
        data.put("state_count", count);
        Files.write(Path.of(args[0], "native-redstone-conductors.bin"), conductors);
        Files.write(Path.of(args[0], "native-redstone-plate-support.bin"), plateSupport);
        Files.writeString(Path.of(args[0], "native-redstone.json"), new Gson().toJson(data));
    }
}
