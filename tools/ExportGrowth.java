/* Java 26.1 random ticks on a small in-memory block arrangement. */
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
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
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.FluidTags;
import net.minecraft.tags.TagKey;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.level.gamerules.GameRules;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.level.material.*;
import net.minecraft.world.phys.*;

public final class ExportGrowth {
    private static final BlockPos POS = new BlockPos(-1,64,16);

    private static class Draws extends LegacyRandomSource {
        private int draw;
        final List<Integer> bounds = new ArrayList<>();
        Draws(int first) { super(0L); draw=first; }
        @Override public int nextInt(int bound) {
            bounds.add(bound);
            if (draw>=bound) throw new AssertionError("draw exceeds "+bound);
            int result=draw;
            draw=0;
            return result;
        }
    }

    private static class World extends ServerLevel {
        Map<BlockPos,BlockState> cells;
        int brightness;
        boolean rain;
        World() { super(null,null,null,null,null,null,false,0L,List.of(),false); }
        @Override public BlockState getBlockState(BlockPos p) {
            return cells.getOrDefault(p,Blocks.AIR.defaultBlockState());
        }
        @Override public FluidState getFluidState(BlockPos p) { return getBlockState(p).getFluidState(); }
        @Override public boolean setBlock(BlockPos p,BlockState state,int flags) {
            cells.put(p.immutable(),state); return true;
        }
        @Override public boolean setBlockAndUpdate(BlockPos p,BlockState state) { return setBlock(p,state,3); }
        @Override public int getRawBrightness(BlockPos p,int skyDarken) { return brightness; }
        @Override public boolean isRainingAt(BlockPos p) { return rain; }
        @Override public List<Entity> getEntities(Entity entity,AABB bounds,Predicate<? super Entity> filter) {
            return List.of();
        }
        @Override public void gameEvent(Holder<GameEvent> kind,Vec3 p,GameEvent.Context event) {}
    }

    private static Set<Identifier> expand(Identifier tag) throws Exception {
        var filename="data/"+tag.getNamespace()+"/tags/block/"+tag.getPath()+".json";
        var values=new HashSet<Identifier>();
        try (var stream=new InputStreamReader(Objects.requireNonNull(
                ExportGrowth.class.getClassLoader().getResourceAsStream(filename)),StandardCharsets.UTF_8)) {
            for (var value : JsonParser.parseReader(stream).getAsJsonObject().getAsJsonArray("values")) {
                var name=value.isJsonObject() ? value.getAsJsonObject().get("id").getAsString() : value.getAsString();
                if (name.startsWith("#")) values.addAll(expand(Identifier.parse(name.substring(1))));
                else values.add(Identifier.parse(name));
            }
        }
        return values;
    }

    private static void bind(Holder<?> holder,Collection<TagKey<?>> tags) throws Exception {
        var method=holder.getClass().getDeclaredMethod("bindTags",Collection.class);
        method.setAccessible(true);
        method.invoke(holder,tags);
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        Map<Holder<?>,List<TagKey<?>>> tags=new HashMap<>();
        for (var tag : List.of(BlockTags.MAINTAINS_FARMLAND,BlockTags.GROWS_CROPS)) {
            for (var key : expand(tag.location())) {
                var block=BuiltInRegistries.BLOCK.getValue(key);
                tags.computeIfAbsent(BuiltInRegistries.BLOCK.wrapAsHolder(block),ignored -> new ArrayList<>()).add(tag);
            }
        }
        for (var entry : tags.entrySet()) bind(entry.getKey(),entry.getValue());
        for (var fluid : List.of(Fluids.WATER,Fluids.FLOWING_WATER))
            bind(BuiltInRegistries.FLUID.wrapAsHolder(fluid),List.of(FluidTags.WATER));

        var access=sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        access.setAccessible(true);
        var world=(World)((sun.misc.Unsafe)access.get(null)).allocateInstance(World.class);
        world.cells=new HashMap<>();
        var rows=new ArrayList<String>();
        rows.add("speed "+GameRules.RANDOM_TICK_SPEED.defaultValue());
        for (var block : List.of(Blocks.WHEAT,Blocks.BEETROOTS,Blocks.CARROTS,Blocks.POTATOES,Blocks.NETHER_WART)) {
            for (int light : new int[]{8,9,15}) for (int moisture : new int[]{0,7})
                for (int draw=0;draw<3;draw++) {
                    world.cells.clear();
                    world.brightness=light;
                    var ground=block==Blocks.NETHER_WART ? Blocks.SOUL_SAND.defaultBlockState()
                      : Blocks.FARMLAND.defaultBlockState().setValue(FarmlandBlock.MOISTURE,moisture);
                    var state=block.defaultBlockState();
                    world.cells.put(POS,state);
                    world.cells.put(POS.below(),ground);
                    var rng=new Draws(draw);
                    state.randomTick(world,POS,rng);
                    rows.add("crop "+BuiltInRegistries.BLOCK.getKey(block)+" "+light+" "+moisture+" "+
                        draw+" "+Block.getId(world.getBlockState(POS))+" "+rng.bounds);
                }
        }
        for (int age : new int[]{0,14,15}) for (int count : new int[]{1,2,3,4}) for (boolean blocked : new boolean[]{false,true}) {
            world.cells.clear();
            var cane=Blocks.SUGAR_CANE.defaultBlockState();
            for (int i=1;i<count;i++) world.cells.put(POS.below(i),cane);
            var state=cane.setValue(SugarCaneBlock.AGE,age);
            world.cells.put(POS,state);
            if (blocked) world.cells.put(POS.above(),Blocks.STONE.defaultBlockState());
            state.randomTick(world,POS,new Draws(0));
            rows.add("cane "+age+" "+count+" "+blocked+" "+Block.getId(world.getBlockState(POS))+
                " "+Block.getId(world.getBlockState(POS.above())));
        }
        for (int moisture : new int[]{0,1,7}) for (int wet=0;wet<5;wet++) for (boolean planted : new boolean[]{false,true}) {
            world.cells.clear();
            world.rain=wet==4;
            var soil=Blocks.FARMLAND.defaultBlockState().setValue(FarmlandBlock.MOISTURE,moisture);
            world.cells.put(POS,soil);
            if (planted) world.cells.put(POS.above(),Blocks.WHEAT.defaultBlockState());
            if (wet==1) world.cells.put(POS.offset(4,0,-4),Blocks.WATER.defaultBlockState());
            if (wet==2) world.cells.put(POS.offset(4,1,-4),Blocks.OAK_SLAB.defaultBlockState().setValue(BlockStateProperties.WATERLOGGED,true));
            if (wet==3) world.cells.put(POS.offset(5,0,-4),Blocks.WATER.defaultBlockState());
            soil.randomTick(world,POS,new Draws(0));
            rows.add("farm "+moisture+" "+wet+" "+planted+" "+Block.getId(world.getBlockState(POS)));
        }
        Files.write(Path.of(args[0],"native-growth.txt"),rows);
    }
}
