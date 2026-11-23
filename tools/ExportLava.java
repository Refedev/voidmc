/* Development-only 26.1 lava probes with controlled level inputs. */
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.FluidTags;
import net.minecraft.tags.BlockTags;
import net.minecraft.util.RandomSource;
import net.minecraft.world.attribute.EnvironmentAttributeReader;
import net.minecraft.world.attribute.EnvironmentAttributes;
import net.minecraft.world.attribute.EnvironmentAttributeMap;
import net.minecraft.world.attribute.EnvironmentAttributeSystem;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.LevelAccessor;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.LiquidBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.gamerules.GameRules;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.level.material.FlowingFluid;
import net.minecraft.world.level.material.Fluid;
import net.minecraft.world.level.material.FluidState;
import net.minecraft.world.level.material.Fluids;
import net.minecraft.world.level.material.LavaFluid;
import net.minecraft.world.level.levelgen.LegacyRandomSource;

public final class ExportLava {
    private static Set<Block> tag(String id, Set<String> active) throws Exception {
        if (!active.add(id)) throw new IllegalStateException("Block tag recursion: " + id);
        var name = Identifier.parse(id);
        var path = "data/" + name.getNamespace() + "/tags/block/" + name.getPath() + ".json";
        try (var input = new InputStreamReader(Objects.requireNonNull(
                ExportLava.class.getClassLoader().getResourceAsStream(path)), StandardCharsets.UTF_8)) {
            Set<Block> blocks = new HashSet<>();
            for (var entry : JsonParser.parseReader(input).getAsJsonObject().getAsJsonArray("values")) {
                var value = entry.isJsonObject() ? entry.getAsJsonObject().get("id").getAsString() : entry.getAsString();
                if (value.startsWith("#")) blocks.addAll(tag(value.substring(1), active));
                else blocks.add(BuiltInRegistries.BLOCK.getValue(Identifier.parse(value)));
            }
            return blocks;
        } finally {
            active.remove(id);
        }
    }

    private static void bindTag(Object holder, Object tag) throws Exception {
        var bind = holder.getClass().getDeclaredMethod("bindTags", Collection.class);
        bind.setAccessible(true);
        bind.invoke(holder, List.of(tag));
    }

    private static final class ProbeWorld extends ServerLevel {
        Map<BlockPos, BlockState> blocks;
        List<Integer> effects;
        GameRules rules;
        EnvironmentAttributeSystem environment;
        RandomSource random;
        ProbeWorld() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos position) {
            return blocks.getOrDefault(position, Blocks.AIR.defaultBlockState());
        }
        @Override public FluidState getFluidState(BlockPos position) {
            return getBlockState(position).getFluidState();
        }
        @Override public GameRules getGameRules() { return rules; }
        @Override public RandomSource getRandom() { return random; }
        @Override public EnvironmentAttributeSystem environmentAttributes() { return environment; }
        @Override public boolean setBlockAndUpdate(BlockPos position, BlockState state) {
            blocks.put(position, state);
            return true;
        }
        @Override public boolean setBlock(BlockPos position, BlockState state, int flags) {
            return setBlockAndUpdate(position, state);
        }
        @Override public void levelEvent(Entity source, int event, BlockPos position, int data) {
            effects.add(event);
        }
    }

    private static final class Draw extends LegacyRandomSource {
        final int choice;
        int calls;
        Draw(int choice) { super(0L); this.choice = choice; }
        @Override public int nextInt(int bound) {
            if (bound != 4) throw new AssertionError("expected lava delay draw");
            calls++;
            return choice;
        }
    }

    @SuppressWarnings("unchecked")
    private static <T> T proxy(Class<T> type, String method, Object value) {
        return (T) Proxy.newProxyInstance(type.getClassLoader(), new Class<?>[]{type}, (object, call, args) -> {
            if (call.getName().equals(method)) {
                if (method.equals("getDimensionValue") && args[0] != EnvironmentAttributes.FAST_LAVA)
                    throw new AssertionError("wrong environment attribute");
                return value;
            }
            throw new UnsupportedOperationException(call.getName());
        });
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        for (var fluid : List.of(Fluids.LAVA, Fluids.FLOWING_LAVA, Fluids.WATER, Fluids.FLOWING_WATER)) {
            bindTag(BuiltInRegistries.FLUID.wrapAsHolder(fluid),
                Fluids.LAVA.isSame(fluid) ? FluidTags.LAVA : FluidTags.WATER);
        }
        for (var sign : tag(BlockTags.SIGNS.location().toString(), new HashSet<>()))
            bindTag(sign.builtInRegistryHolder(), BlockTags.SIGNS);
        var lava = (LavaFluid) Fluids.LAVA;
        var result = new StringBuilder();
        result.append("lava-source-default ").append(GameRules.LAVA_SOURCE_CONVERSION.defaultValue()).append('\n');
        for (var liquid : List.of(Blocks.WATER, Blocks.LAVA)) {
            for (int level = 0; level < 16; level++) {
                var state = liquid.defaultBlockState().setValue(LiquidBlock.LEVEL, level);
                var fluid = state.getFluidState();
                result.append("state ").append(liquid == Blocks.WATER ? "water" : "lava").append(' ')
                    .append(level).append(' ').append(Block.getId(state)).append(' ')
                    .append(fluid.isSource()).append(' ').append(fluid.getAmount()).append(' ')
                    .append(fluid.getValue(FlowingFluid.FALLING)).append('\n');
            }
        }
        for (boolean fast : new boolean[]{false, true}) {
            var environment = proxy(EnvironmentAttributeReader.class, "getDimensionValue", fast);
            var world = proxy(LevelReader.class, "environmentAttributes", environment);
            result.append("environment ").append(fast).append(' ').append(lava.getTickDelay(world)).append(' ')
                .append(lava.getSlopeFindDistance(world)).append(' ').append(lava.getDropOff(world)).append('\n');
        }
        var access = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        access.setAccessible(true);
        var world = (ProbeWorld) ((sun.misc.Unsafe) access.get(null)).allocateInstance(ProbeWorld.class);
        world.blocks = new HashMap<>();
        world.effects = new ArrayList<>();
        world.rules = new GameRules(FeatureFlags.DEFAULT_FLAGS);
        var mix = LiquidBlock.class.getDeclaredMethod("shouldSpreadLiquid", Level.class, BlockPos.class, BlockState.class);
        mix.setAccessible(true);
        var spread = LavaFluid.class.getDeclaredMethod("spreadTo",
            LevelAccessor.class, BlockPos.class, BlockState.class, Direction.class, FluidState.class);
        spread.setAccessible(true);
        var contact = List.of(Blocks.WATER.defaultBlockState(),
            Blocks.WATER.defaultBlockState().setValue(LiquidBlock.LEVEL, 4),
            Blocks.OAK_SLAB.defaultBlockState().setValue(BlockStateProperties.WATERLOGGED, true));
        var origin = new BlockPos(0, 64, 0);
        for (int level : new int[]{0, 2, 8, 15}) {
            for (var direction : Direction.values()) for (var other : contact) {
                var initial = Blocks.LAVA.defaultBlockState().setValue(LiquidBlock.LEVEL, level);
                world.blocks.clear();
                world.effects.clear();
                world.blocks.put(origin, initial);
                world.blocks.put(origin.relative(direction), other);
                var flow = mix.invoke(Blocks.LAVA, world, origin, initial);
                result.append("contact ").append(level).append(' ').append(direction).append(' ')
                    .append(Block.getId(other)).append(' ').append(Block.getId(world.getBlockState(origin))).append(' ')
                    .append(flow).append(' ').append(world.effects.size()).append('\n');
            }
        }
        for (var direction : Direction.values()) {
            var initial = Blocks.LAVA.defaultBlockState();
            world.blocks.clear();
            world.effects.clear();
            world.blocks.put(origin, initial);
            world.blocks.put(origin.below(), Blocks.SOUL_SOIL.defaultBlockState());
            world.blocks.put(origin.relative(direction), Blocks.BLUE_ICE.defaultBlockState());
            var flow = mix.invoke(Blocks.LAVA, world, origin, initial);
            result.append("ice ").append(direction).append(' ').append(Block.getId(world.getBlockState(origin)))
                .append(' ').append(flow).append('\n');
        }
        for (var ice : Direction.values()) for (var water : Direction.values()) {
            if (ice == water || ice == Direction.DOWN || water == Direction.DOWN) continue;
            var initial = Blocks.LAVA.defaultBlockState();
            world.blocks.clear();
            world.effects.clear();
            world.blocks.put(origin, initial);
            world.blocks.put(origin.below(), Blocks.SOUL_SOIL.defaultBlockState());
            world.blocks.put(origin.relative(ice), Blocks.BLUE_ICE.defaultBlockState());
            world.blocks.put(origin.relative(water), Blocks.WATER.defaultBlockState());
            mix.invoke(Blocks.LAVA, world, origin, initial);
            result.append("clash ").append(ice).append(' ').append(water).append(' ')
                .append(Block.getId(world.getBlockState(origin))).append('\n');
        }
        for (var target : contact) {
            world.blocks.clear();
            world.effects.clear();
            world.blocks.put(origin, target);
            spread.invoke(lava, world, origin, target, Direction.DOWN, Fluids.LAVA.defaultFluidState());
            result.append("down ").append(Block.getId(target)).append(' ')
                .append(Block.getId(world.getBlockState(origin))).append(' ').append(world.effects).append('\n');
        }
        var newFluid = FlowingFluid.class.getDeclaredMethod("getNewLiquid", ServerLevel.class, BlockPos.class, BlockState.class);
        newFluid.setAccessible(true);
        var sides = FlowingFluid.class.getDeclaredMethod("getSpread", ServerLevel.class, BlockPos.class, BlockState.class);
        sides.setAccessible(true);
        for (boolean fast : new boolean[]{false, true}) {
            var attrs = EnvironmentAttributeMap.builder().set(EnvironmentAttributes.FAST_LAVA, fast).build();
            world.environment = EnvironmentAttributeSystem.builder().addConstantLayer(attrs).build();
            for (int level = 0; level < 16; level++) for (var direction : List.of(Direction.UP, Direction.NORTH)) {
                world.blocks.clear();
                world.blocks.put(origin.below(), Blocks.STONE.defaultBlockState());
                world.blocks.put(origin.relative(direction), Blocks.LAVA.defaultBlockState().setValue(LiquidBlock.LEVEL, level));
                var next = (FluidState) newFluid.invoke(lava, world, origin, world.getBlockState(origin));
                result.append("flow ").append(fast).append(' ').append(direction).append(' ').append(level)
                    .append(' ').append(Block.getId(next.createLegacyBlock())).append('\n');
            }
            for (String terrain : List.of("far_gap", "near_gap", "flow_gate", "blocked")) {
                world.blocks.clear();
                for (int x = -6; x <= 6; x++) for (int z = -6; z <= 6; z++)
                    world.blocks.put(origin.offset(x, -1, z), Blocks.STONE.defaultBlockState());
                int gap = switch (terrain) {
                    case "near_gap", "flow_gate" -> 2;
                    default -> 4;
                };
                world.blocks.remove(origin.offset(gap, -1, 0));
                var root = Blocks.LAVA.defaultBlockState();
                world.blocks.put(origin, root);
                if (terrain.equals("flow_gate")) {
                    world.blocks.put(origin.east(), root.setValue(LiquidBlock.LEVEL, 4));
                } else if (terrain.equals("blocked")) {
                    world.blocks.put(origin.east(), Blocks.STONE.defaultBlockState());
                }
                var spreadMap = (Map<?, ?>) sides.invoke(lava, world, origin, root);
                int directions = 0;
                for (var direction : spreadMap.keySet()) directions |= 1 << ((Direction) direction).get3DDataValue();
                result.append("slope ").append(fast).append(' ').append(terrain).append(' ').append(directions).append('\n');
            }
            for (int[] pair : new int[][]{{6, 2}, {2, 6}, {8, 2}, {2, 8}, {2, 0}}) {
                var old = Blocks.LAVA.defaultBlockState().setValue(LiquidBlock.LEVEL, pair[0]).getFluidState();
                var next = Blocks.LAVA.defaultBlockState().setValue(LiquidBlock.LEVEL, pair[1]).getFluidState();
                for (boolean above : new boolean[]{false, true}) for (int choice : new int[]{0, 1}) {
                    world.blocks.clear();
                    if (above) world.blocks.put(origin.above(), Blocks.LAVA.defaultBlockState());
                    var draw = new Draw(choice);
                    world.random = draw;
                    int delay = lava.getSpreadDelay(world, origin, old, next);
                    result.append("delay ").append(fast).append(' ').append(pair[0]).append(' ').append(pair[1])
                        .append(' ').append(above).append(' ').append(choice).append(' ').append(delay)
                        .append(' ').append(draw.calls).append('\n');
                }
            }
        }
        var canHold = FlowingFluid.class.getDeclaredMethod("canHoldFluid",
            BlockGetter.class, BlockPos.class, BlockState.class, Fluid.class);
        canHold.setAccessible(true);
        byte[] mask = new byte[(Block.BLOCK_STATE_REGISTRY.size() + 7) / 8];
        world.blocks.clear();
        int count = 0;
        for (var state : Block.BLOCK_STATE_REGISTRY) {
            world.blocks.put(origin, state);
            if ((boolean) canHold.invoke(null, world, origin, state, Fluids.FLOWING_LAVA)) {
                int blockId = Block.getId(state);
                mask[blockId / 8] |= (byte) (1 << (blockId % 8));
                count++;
            }
        }
        result.append("host ").append(Block.BLOCK_STATE_REGISTRY.size()).append(' ').append(count).append('\n');
        Files.write(Path.of(args[0], "lava-host.bin"), mask);
        Files.writeString(Path.of(args[0], "native-lava-cases.txt"), result.toString());
    }
}
