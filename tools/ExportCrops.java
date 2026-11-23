/* Controlled Java 26.1 tilling and bone-meal interactions. */
import com.google.gson.JsonParser;
import com.mojang.authlib.GameProfile;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.*;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.TagKey;
import net.minecraft.util.RandomSource;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.*;
import net.minecraft.world.item.context.UseOnContext;
import net.minecraft.world.level.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.world.level.material.*;
import net.minecraft.world.phys.*;

public final class ExportCrops {
    private static final BlockPos POS = new BlockPos(-1,64,16);

    private static class Draws extends LegacyRandomSource {
        private final int[] values;
        private int index;
        final List<Integer> bounds = new ArrayList<>();

        Draws(int... values) { super(0L);this.values = values; }
        @Override public int nextInt(int bound) {
            bounds.add(bound);
            int draw = index < values.length ? values[index++] : 0;
            if (draw < 0 || draw >= bound) throw new AssertionError("fixed draw exceeds " + bound);
            return draw;
        }
    }

    private static class World extends ServerLevel {
        Map<BlockPos,BlockState> cells;
        Draws draws;
        Player player;
        String sound, event;
        int brightness;

        World() { super(null,null,null,null,null,null,false,0L,List.of(),false); }
        @Override public BlockState getBlockState(BlockPos p) {
            return cells.getOrDefault(p,Blocks.AIR.defaultBlockState());
        }
        @Override public boolean setBlock(BlockPos p,BlockState state,int flags) {
            cells.put(p.immutable(),state);
            return true;
        }
        @Override public boolean setBlockAndUpdate(BlockPos p,BlockState state) { return setBlock(p,state,3); }
        @Override public int getRawBrightness(BlockPos p,int skyDarken) { return brightness; }
        @Override public RandomSource getRandom() { return draws; }
        @Override public RegistryAccess registryAccess() {
            return RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        }
        @Override public void gameEvent(Holder<GameEvent> kind,Vec3 p,GameEvent.Context ctx) {}
        @Override public void levelEvent(Entity except,int id,BlockPos p,int data) { event=id+" "+data; }
        @Override public void playSound(Entity except,BlockPos p,SoundEvent sound,SoundSource source,float vol,float pitch) {
            this.sound=BuiltInRegistries.SOUND_EVENT.getKey(sound)+" "+source.ordinal()+" "+vol+" "+pitch+" "+sound.getRange(vol);
        }
    }

    private static class Actor extends Player {
        Actor(Level world) { super(world,new GameProfile(new UUID(0L,0L),"CropProbe")); }
        @Override public GameType gameMode() { return GameType.SURVIVAL; }
        @Override public void gameEvent(Holder<GameEvent> event) {}
    }

    private static class Click extends UseOnContext {
        Click(World world,Item item,Direction face) {
            super(world,item==Items.BONE_MEAL ? world.player : null,
                InteractionHand.MAIN_HAND,new ItemStack(item, item == Items.BONE_MEAL ? 2 : 1),
                new BlockHitResult(Vec3.atCenterOf(POS),face,POS,false));
        }
    }

    private static Set<Identifier> expand(Identifier tag) throws Exception {
        var filename="data/"+tag.getNamespace()+"/tags/block/"+tag.getPath()+".json";
        var values=new HashSet<Identifier>();
        try (var stream=new InputStreamReader(Objects.requireNonNull(
                ExportCrops.class.getClassLoader().getResourceAsStream(filename)),StandardCharsets.UTF_8)) {
            for (var value : JsonParser.parseReader(stream).getAsJsonObject().getAsJsonArray("values")) {
                var name=value.isJsonObject() ? value.getAsJsonObject().get("id").getAsString() : value.getAsString();
                if (name.startsWith("#")) values.addAll(expand(Identifier.parse(name.substring(1))));
                else values.add(Identifier.parse(name));
            }
        }
        return values;
    }

    private static void bindBlockTags() throws Exception {
        Map<Holder<?>,List<TagKey<?>>> memberships=new HashMap<>();
        for (var name : List.of("grows_crops","supports_crops","supports_nether_wart","supports_vegetation",
              "supports_pumpkin_stem","supports_melon_stem","supports_pumpkin_stem_fruit","supports_melon_stem_fruit")) {
            var tag=TagKey.create(net.minecraft.core.registries.Registries.BLOCK,Identifier.parse("minecraft:"+name));
            for (var key : expand(tag.location())) {
                var block=BuiltInRegistries.BLOCK.getValue(key);
                memberships.computeIfAbsent(BuiltInRegistries.BLOCK.wrapAsHolder(block),ignored -> new ArrayList<>()).add(tag);
            }
        }
        for (var entry : memberships.entrySet()) {
            var bind=entry.getKey().getClass().getDeclaredMethod("bindTags",Collection.class);
            bind.setAccessible(true);
            bind.invoke(entry.getKey(),entry.getValue());
        }
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup=VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        bindBlockTags();
        var access=sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        access.setAccessible(true);
        var unsafe=(sun.misc.Unsafe)access.get(null);
        var world=(World)unsafe.allocateInstance(World.class);
        world.player=(Actor)unsafe.allocateInstance(Actor.class);
        world.cells=new HashMap<>();
        world.brightness=15;
        world.draws=new Draws();
        var rows=new ArrayList<String>();
        var directions=Direction.Plane.HORIZONTAL.stream().toList();
        rows.add("horizontal "+String.join(" ",directions.stream().map(Direction::getName).toList()));
        var hoes=BuiltInRegistries.ITEM.stream().filter(item -> item instanceof HoeItem).toList();
        for (var hoe : hoes) rows.add("hoe "+BuiltInRegistries.ITEM.getId(hoe)+" "+new ItemStack(hoe).getMaxDamage());
        for (var ground : List.of(Blocks.DIRT,Blocks.GRASS_BLOCK,Blocks.DIRT_PATH,Blocks.COARSE_DIRT,Blocks.STONE))
            for (var dir : List.of(Direction.DOWN,Direction.UP,Direction.NORTH)) for (var blocked : new boolean[]{false,true}) {
                world.cells.clear();
                world.cells.put(POS,ground.defaultBlockState());
                if (blocked) world.cells.put(POS.above(),Blocks.STONE.defaultBlockState());
                world.sound=null;
                var result=Items.WOODEN_HOE.useOn(new Click(world,Items.WOODEN_HOE,dir));
                rows.add("till "+BuiltInRegistries.BLOCK.getKey(ground)+" "+dir.getName()+" "+blocked+" "+
                    result.getClass().getSimpleName()+" "+Block.getId(world.getBlockState(POS))+" "+(world.sound!=null));
                if (world.sound!=null && rows.stream().noneMatch(s -> s.startsWith("sound "))) rows.add("sound "+world.sound);
            }
        rows.add("roots "+BuiltInRegistries.ITEM.getId(Items.HANGING_ROOTS));
        rows.add("meal_item "+BuiltInRegistries.ITEM.getId(Items.BONE_MEAL));
        var canHold=FlowingFluid.class.getDeclaredMethod("canHoldFluid",BlockGetter.class,BlockPos.class,BlockState.class,Fluid.class);
        canHold.setAccessible(true);
        for (var item : List.of(Items.WHEAT_SEEDS,Items.BEETROOT_SEEDS,Items.CARROT,Items.POTATO,
                               Items.PUMPKIN_SEEDS,Items.MELON_SEEDS,Items.NETHER_WART)) {
            var plant=((BlockItem)item).getBlock();
            var key=BuiltInRegistries.BLOCK.getKey(plant);
            var states=plant.getStateDefinition().getPossibleStates();
            rows.add("seed "+BuiltInRegistries.ITEM.getKey(item)+" "+BuiltInRegistries.ITEM.getId(item)+" "+key
                +" "+Block.getId(plant.defaultBlockState())+" "+states.size());
            rows.add("wash "+key+" "+canHold.invoke(null,world,POS,plant.defaultBlockState(),Fluids.WATER));
            for (var state : states) for (int draw=0;draw<4;draw++) {
                world.cells.clear();
                world.cells.put(POS,state);
                world.cells.put(POS.below(),(plant==Blocks.NETHER_WART?Blocks.SOUL_SAND:Blocks.FARMLAND).defaultBlockState());
                world.draws=new Draws(draw,1);
                world.event=null;
                var use=new Click(world,Items.BONE_MEAL,Direction.UP);
                var result=Items.BONE_MEAL.useOn(use);
                rows.add("meal "+key+" "+Block.getId(state)+" "+draw+" "+Block.getId(world.getBlockState(POS))
                    +" "+use.getItemInHand().getCount()+" "+result.getClass().getSimpleName()+" "+(world.event!=null));
                if (world.event!=null && rows.stream().noneMatch(s -> s.startsWith("particles "))) rows.add("particles "+world.event);
            }
            for (int light : new int[]{7,8,9}) for (var soil : List.of(Blocks.DIRT,Blocks.FARMLAND,Blocks.SOUL_SAND)) {
                world.cells.clear();world.brightness=light;
                world.cells.put(POS.below(),soil.defaultBlockState());
                rows.add("support "+key+" "+light+" "+BuiltInRegistries.BLOCK.getKey(soil)+" "+plant.defaultBlockState().canSurvive(world,POS));
            }
            world.brightness=15;
        }
        for (var stem : List.of(Blocks.PUMPKIN_STEM,Blocks.MELON_STEM))
            for (int direction=0;direction<4;direction++) for (int light : new int[]{8,9}) {
                world.cells.clear();world.brightness=light;
                world.cells.put(POS,stem.defaultBlockState().setValue(StemBlock.AGE,5));
                world.cells.put(POS.below(),Blocks.FARMLAND.defaultBlockState());
                var fruit=POS.relative(directions.get(direction));
                world.cells.put(fruit.below(),Blocks.DIRT.defaultBlockState());
                world.draws=new Draws(0,0,direction);
                BoneMealItem.growCrop(new ItemStack(Items.BONE_MEAL),world,POS);
                rows.add("fruit "+BuiltInRegistries.BLOCK.getKey(stem)+" "+direction+" "+light+" "
                    +Block.getId(world.getBlockState(POS))+" "+Block.getId(world.getBlockState(fruit)));
            }
        for (var stem : List.of(Blocks.ATTACHED_PUMPKIN_STEM,Blocks.ATTACHED_MELON_STEM))
            rows.add("wash "+BuiltInRegistries.BLOCK.getKey(stem)+" "+
                canHold.invoke(null,world,POS,stem.defaultBlockState(),Fluids.WATER));
        for (int mask=0;mask<16;mask++) {
            world.cells.clear();
            world.cells.put(POS,Blocks.FIREFLY_BUSH.defaultBlockState());
            world.cells.put(POS.below(),Blocks.MUD.defaultBlockState());
            world.draws=new Draws();
            for (int i=0;i<4;i++) if ((mask&(1<<i))!=0)
                world.cells.put(POS.relative(directions.get(i)).below(),Blocks.MUD.defaultBlockState());
            boolean success=BoneMealItem.growCrop(new ItemStack(Items.BONE_MEAL),world,POS);
            int changed=-1;
            for (int i=0;i<4;i++) if (world.getBlockState(POS.relative(directions.get(i))).is(Blocks.FIREFLY_BUSH)) changed=i;
            rows.add("bush "+mask+" "+success+" "+changed);
        }
        var growth=CropBlock.class.getDeclaredMethod("getGrowthSpeed",Block.class,BlockGetter.class,BlockPos.class);
        growth.setAccessible(true);
        for (int moisture : new int[]{-1,0,1,7}) for (var all : new boolean[]{false,true})
                for (int crowded=0;crowded<5;crowded++) {
            world.cells.clear();
            if (moisture >= 0) {
                var soil=Blocks.FARMLAND.defaultBlockState().setValue(FarmlandBlock.MOISTURE,moisture);
                int extent=all?1:0;
                for (int x=-extent;x<=extent;x++) for (int z=-extent;z<=extent;z++)
                    world.cells.put(POS.offset(x,-1,z),soil);
            }
            var wheat=Blocks.WHEAT.defaultBlockState();
            if (crowded==1 || crowded==2) world.cells.put(POS.east(),wheat);
            if (crowded==2) world.cells.put(POS.north(),wheat);
            if (crowded==3) world.cells.put(POS.east().north(),wheat);
            if (crowded==4) world.cells.put(POS.north(),Blocks.CARROTS.defaultBlockState());
            rows.add("speed "+moisture+" "+all+" "+crowded+" "+growth.invoke(null,Blocks.WHEAT,world,POS));
        }
        Files.write(Path.of(args[0],"native-farming.txt"),rows);
    }
}
