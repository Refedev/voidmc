/* Exact 26.1 support rules for lightweight water-edge decorations. */
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.tags.*;
import net.minecraft.util.RandomSource;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.LevelAccessor;
import net.minecraft.world.level.LevelReader;
import net.minecraft.world.level.ScheduledTickAccess;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.material.Fluid;
import net.minecraft.world.level.material.FlowingFluid;
import net.minecraft.world.level.material.Fluids;

public final class ExportShorePlants {
    private static Set<Identifier> expand(String group, Identifier tag) throws Exception {
        var resource = "data/" + tag.getNamespace() + "/tags/" + group + "/" + tag.getPath() + ".json";
        Set<Identifier> values = new HashSet<>();
        try (var stream = new InputStreamReader(Objects.requireNonNull(
                ExportShorePlants.class.getClassLoader().getResourceAsStream(resource)), StandardCharsets.UTF_8)) {
            for (var element : JsonParser.parseReader(stream).getAsJsonObject().getAsJsonArray("values")) {
                String name = element.isJsonObject() ? element.getAsJsonObject().get("id").getAsString() : element.getAsString();
                if (name.startsWith("#")) values.addAll(expand(group,Identifier.parse(name.substring(1))));
                else values.add(Identifier.parse(name));
            }
        }
        return values;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        Map<Holder<?>, List<TagKey<?>>> memberships = new HashMap<>();
        for (var tag : List.of(BlockTags.SUPPORTS_SUGAR_CANE,BlockTags.SUPPORTS_SUGAR_CANE_ADJACENTLY,
                               BlockTags.SUPPORTS_LILY_PAD,BlockTags.SUPPORTS_VEGETATION)) {
            for (var id : expand("block", tag.location())) {
                var block = BuiltInRegistries.BLOCK.getValue(id);
                memberships.computeIfAbsent(BuiltInRegistries.BLOCK.wrapAsHolder(block), value -> new ArrayList<>()).add(tag);
            }
        }
        for (var tag : List.of(FluidTags.SUPPORTS_SUGAR_CANE_ADJACENTLY,FluidTags.SUPPORTS_LILY_PAD)) {
            for (var id : expand("fluid", tag.location())) {
                var fluid = BuiltInRegistries.FLUID.getValue(id);
                memberships.computeIfAbsent(BuiltInRegistries.FLUID.wrapAsHolder(fluid), value -> new ArrayList<>()).add(tag);
            }
        }
        for (var entry : memberships.entrySet()) {
            var bind = entry.getKey().getClass().getDeclaredMethod("bindTags", Collection.class);
            bind.setAccessible(true);
            bind.invoke(entry.getKey(),entry.getValue());
        }
        var air = Blocks.AIR.defaultBlockState();
        var water = Blocks.WATER.defaultBlockState();
        var wet = Blocks.OAK_SLAB.defaultBlockState().setValue(BlockStateProperties.WATERLOGGED,true);
        var current = Blocks.WATER.defaultBlockState().setValue(BlockStateProperties.LEVEL,6);
        var plants = List.of(Blocks.SUGAR_CANE, Blocks.LILY_PAD, Blocks.FIREFLY_BUSH,
            Blocks.BLUE_ORCHID, Blocks.SHORT_GRASS);
        var supports = List.of(Blocks.SAND,Blocks.GRAVEL,Blocks.GRASS_BLOCK,Blocks.DIRT,Blocks.MUD,
            Blocks.CLAY,Blocks.ICE,Blocks.FROSTED_ICE,Blocks.SUGAR_CANE,Blocks.MOSS_BLOCK,Blocks.LAVA,Blocks.WATER);
        var neighbors = List.of(air,water,wet,current,Blocks.ICE.defaultBlockState(),Blocks.FROSTED_ICE.defaultBlockState());
        Map<BlockPos,BlockState> cells = new HashMap<>();
        var view = (LevelReader) Proxy.newProxyInstance(LevelReader.class.getClassLoader(),new Class<?>[]{LevelReader.class},
            (object, call, inputs) -> switch(call.getName()) {
                case "getBlockState" -> cells.getOrDefault((BlockPos)inputs[0],air);
                case "getFluidState" -> cells.getOrDefault((BlockPos)inputs[0],air).getFluidState();
                default -> throw new UnsupportedOperationException(call.getName());
            });
        var output = new ArrayList<String>();
        var position = new BlockPos(-1,64,16);
        for (var plant : plants) {
            var state=plant.defaultBlockState();
            output.add("plant " + BuiltInRegistries.BLOCK.getKey(plant) + " " + Block.getId(state)
                + " " + state.getLightEmission() + " " + state.getFluidState().isEmpty());
            for (var support : supports) for (var neighbor : neighbors) for (boolean flooded : new boolean[]{false,true}) {
                cells.clear();
                cells.put(position.below(),support.defaultBlockState());
                cells.put(position.below().east(),neighbor);
                cells.put(position,flooded?water:air);
                output.add("survive " + Block.getId(state) + " " + Block.getId(support.defaultBlockState())
                    + " " + Block.getId(neighbor) + " " + flooded + " " + state.canSurvive(view,position));
            }
        }
        for (var ground : List.of(Blocks.MUD, Blocks.CLAY, Blocks.GRASS_BLOCK, Blocks.SAND, Blocks.WATER)) {
            output.add("material " + BuiltInRegistries.BLOCK.getKey(ground) + " " + Block.getId(ground.defaultBlockState()));
        }
        Files.write(Path.of(args[0],"native-shore-plants.txt"),output);
        var gameplay = new ArrayList<String>();
        gameplay.add("item " + BuiltInRegistries.ITEM.getId(Items.LILY_PAD) + " " +
            Items.LILY_PAD.getClass().getSimpleName() + " " + Items.LILY_PAD.useOn(null).getClass().getSimpleName());
        gameplay.add("item " + BuiltInRegistries.ITEM.getId(Items.SUGAR_CANE) + " " +
            Items.SUGAR_CANE.getClass().getSimpleName());
        gameplay.add("item " + BuiltInRegistries.ITEM.getId(Items.FIREFLY_BUSH) + " " +
            Items.FIREFLY_BUSH.getClass().getSimpleName());
        var fluids = MessageDigest.getInstance("SHA-256");
        for (var state : Block.BLOCK_STATE_REGISTRY) {
            var fluid = state.getFluidState();
            fluids.update((byte)((fluid.is(FluidTags.SUPPORTS_SUGAR_CANE_ADJACENTLY) ? 1 : 0)
                | (fluid.is(FluidTags.SUPPORTS_LILY_PAD) ? 2 : 0) | (fluid.isSource() ? 4 : 0)));
        }
        gameplay.add("fluid_mask " + HexFormat.of().formatHex(fluids.digest()));

        var delays = new ArrayList<Integer>();
        var ticks = (ScheduledTickAccess) Proxy.newProxyInstance(ScheduledTickAccess.class.getClassLoader(),
            new Class<?>[]{ScheduledTickAccess.class}, (object, call, inputs) -> {
                if (!call.getName().equals("scheduleTick") || !position.equals(inputs[0]))
                    throw new UnsupportedOperationException(call.getName());
                delays.add((Integer)inputs[2]);
                return null;
            });
        var random = RandomSource.create(42L);
        for (var plant : plants) for (boolean supported : new boolean[]{false,true}) {
            cells.clear();delays.clear();
            var below = supported ? (plant == Blocks.LILY_PAD ? water : Blocks.MUD.defaultBlockState()) : air;
            cells.put(position.below(),below);
            if (supported && plant == Blocks.SUGAR_CANE) cells.put(position.below().east(),water);
            var state=plant.defaultBlockState();
            var result=state.updateShape(view,ticks,position,Direction.DOWN,position.below(),below,random);
            gameplay.add("update " + Block.getId(state) + " " + supported + " " + Block.getId(result) +
                " " + (delays.isEmpty() ? 0 : delays.getFirst()));
            if (delays.size() > 1) throw new IllegalStateException("duplicate scheduled check");
        }
        var accessor = (LevelAccessor) Proxy.newProxyInstance(LevelAccessor.class.getClassLoader(),
            new Class<?>[]{LevelAccessor.class}, (object, call, inputs) -> {
                if (!call.getName().equals("neighborShapeChanged"))
                    throw new UnsupportedOperationException(call.getName());
                var changed = (BlockPos)inputs[1];
                var source = (BlockPos)inputs[2];
                gameplay.add("notify " + (changed.getX()-source.getX()) + " " +
                    (changed.getY()-source.getY()) + " " + (changed.getZ()-source.getZ()));
                return null;
            });
        air.updateNeighbourShapes(accessor,position.below().east(),Block.UPDATE_ALL);
        var canHold = FlowingFluid.class.getDeclaredMethod("canHoldFluid",
            BlockGetter.class, BlockPos.class, BlockState.class, Fluid.class);
        canHold.setAccessible(true);
        for (var plant : plants) {
            var state=plant.defaultBlockState();
            gameplay.add("flow_host " + Block.getId(state) + " " +
                canHold.invoke(null,view,position,state,Fluids.WATER) + " " +
                canHold.invoke(null,view,position,state,Fluids.LAVA));
        }
        Files.write(Path.of(args[0],"native-shore-gameplay.txt"),gameplay);
    }
}
