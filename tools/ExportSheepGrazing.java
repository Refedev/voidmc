import java.lang.reflect.*;
import java.util.*;
import com.mojang.authlib.GameProfile;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.core.*;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.animal.sheep.Sheep;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.ai.goal.*;
import net.minecraft.world.entity.ai.navigation.PathNavigation;
import net.minecraft.world.level.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.*;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.pathfinder.PathFinder;
import net.minecraft.world.level.gamerules.GameRules;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.item.*;
import net.minecraft.world.*;
import net.minecraft.world.phys.Vec3;
import net.minecraft.network.syncher.*;
import net.minecraft.sounds.*;
import net.minecraft.util.*;
import net.minecraft.tags.BlockTags;
import sun.misc.Unsafe;

public class ExportSheepGrazing {
    static Unsafe unsafe;
    static void set(Object actor,Class<?> owner,String name,Object value)throws Exception {
        Field f=owner.getDeclaredField(name);f.setAccessible(true);f.set(actor,value);
    }
    static class FixedRandom extends net.minecraft.world.level.levelgen.LegacyRandomSource {
        int bound,draw;
        FixedRandom(){super(1);}
        public int nextInt(int n){bound=n;return draw;}
    }
    static class Navigation extends PathNavigation {
        Navigation(){super(null,null);}
        protected PathFinder createPathFinder(int n){return null;}
        protected Vec3 getTempMobPos(){return Vec3.ZERO;}
        protected boolean canUpdatePath(){return false;}
        public boolean canNavigateGround(){return true;}
        public void stop(){}
    }
    static class World extends ServerLevel {
        GameRules rules;int mode,frame,startFrame,eatFrame,writes,sounds;boolean removed;Entity excluded;
        World(){super(null,null,null,null,null,null,false,0L,List.of(),false);}
        public GameRules getGameRules(){return rules;}
        public BlockState getBlockState(BlockPos pos){
            if(pos.equals(BlockPos.ZERO))return mode==1&&!removed?Blocks.SHORT_GRASS.defaultBlockState():Blocks.AIR.defaultBlockState();
            if(pos.equals(BlockPos.ZERO.below()))return mode>=2&&!removed?
                Blocks.GRASS_BLOCK.defaultBlockState().setValue(BlockStateProperties.SNOWY,mode==3):Blocks.DIRT.defaultBlockState();
            return Blocks.AIR.defaultBlockState();
        }
        public boolean destroyBlock(BlockPos pos,boolean drops){removed=true;writes++;return true;}
        public boolean setBlock(BlockPos pos,BlockState state,int flags){removed=true;writes++;return true;}
        public void levelEvent(int id,BlockPos pos,int data){}
        public void broadcastEntityEvent(Entity actor,byte status){if(startFrame<0)startFrame=frame;}
        public void playSound(Entity actor,Entity target,SoundEvent sound,SoundSource category,float volume,float pitch){sounds++;excluded=actor;}
        public void gameEvent(Holder<GameEvent> event,Vec3 pos,GameEvent.Context context){}
    }
    static class Animal extends Sheep {
        World world;boolean infant;FixedRandom random;PathNavigation navigation;
        Animal(){super(EntityType.SHEEP,null);}
        public boolean isBaby(){return infant;}
        public boolean isAlive(){return true;}
        public RandomSource getRandom(){return random;}
        public PathNavigation getNavigation(){return navigation;}
        public BlockPos blockPosition(){return BlockPos.ZERO;}
        public void onSyncedDataUpdated(EntityDataAccessor<?> key){}
        public InteractionResult interact(Player player,InteractionHand hand,Vec3 point){return InteractionResult.PASS;}
        public void ate(){if(world.eatFrame<0)world.eatFrame=world.frame;super.ate();}
        @SuppressWarnings({"rawtypes","unchecked"})
        void initialize(World source)throws Exception {
            world=source;random=new FixedRandom();navigation=(Navigation)unsafe.allocateInstance(Navigation.class);
            set(this,Entity.class,"type",EntityType.SHEEP);set(this,Entity.class,"level",source);set(this,Entity.class,"position",Vec3.ZERO);
            var builder=new SynchedEntityData.Builder(this);
            String[] names={"DATA_SHARED_FLAGS_ID","DATA_AIR_SUPPLY_ID","DATA_CUSTOM_NAME","DATA_CUSTOM_NAME_VISIBLE",
                "DATA_SILENT","DATA_NO_GRAVITY","DATA_POSE","DATA_TICKS_FROZEN"};
            Object[] values={(byte)0,300,Optional.empty(),false,false,false,Pose.STANDING,0};
            for(int i=0;i<names.length;i++) {var f=Entity.class.getDeclaredField(names[i]);f.setAccessible(true);builder.define((EntityDataAccessor)f.get(null),values[i]);}
            defineSynchedData(builder);set(this,Entity.class,"entityData",builder.build());
        }
    }
    static class Person extends Player {
        boolean creative;ItemStack held;
        Person(){super(null,new GameProfile(UUID.randomUUID(),"probe"));}
        public GameType gameMode(){return creative?GameType.CREATIVE:GameType.SURVIVAL;}
        public boolean hasInfiniteMaterials(){return creative;}
        public ItemStack getItemInHand(InteractionHand hand){return held;}
        public void setItemInHand(InteractionHand hand,ItemStack item){held=item;}
        public void awardStat(net.minecraft.stats.Stat<?> stat,int amount){}
    }
    static class GoalProbe extends EatBlockGoal {
        GoalProbe(Mob mob){super(mob);}
        int delay(int ticks){return adjustedTickDelay(ticks);}
    }
    static World world(int mode,boolean grief)throws Exception {
        World w=(World)unsafe.allocateInstance(World.class);w.mode=mode;w.startFrame=w.eatFrame=-1;
        w.rules=new GameRules(FeatureFlags.DEFAULT_FLAGS);w.rules.set(GameRules.MOB_GRIEFING,grief,null);return w;
    }
    public static void main(String[] args)throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var jar=java.nio.file.Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        var hash=java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(java.nio.file.Files.readAllBytes(jar)));
        if(!hash.equals("bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840"))throw new AssertionError(hash);
        System.out.println("jar "+hash);
        var lookup=VanillaRegistries.createLookup();for(var pending:BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup))pending.apply();
        var uf=Unsafe.class.getDeclaredField("theUnsafe");uf.setAccessible(true);unsafe=(Unsafe)uf.get(null);
        var tag=com.google.gson.JsonParser.parseReader(new java.io.InputStreamReader(ExportSheepGrazing.class.getResourceAsStream("/data/minecraft/tags/block/edible_for_sheep.json"))).getAsJsonObject();
        for(var value:tag.getAsJsonArray("values")) {
            var block=BuiltInRegistries.BLOCK.getValue(Identifier.parse(value.getAsString()));var holder=block.builtInRegistryHolder();
            var bind=holder.getClass().getDeclaredMethod("bindTags",Collection.class);bind.setAccessible(true);bind.invoke(holder,List.of(BlockTags.EDIBLE_FOR_SHEEP));
            for(var state:block.getStateDefinition().getPossibleStates())System.out.println("edible "+Block.getId(state));
        }
        for(boolean baby:new boolean[]{false,true})for(int mode=0;mode<4;mode++)for(boolean grief:new boolean[]{false,true}) {
            World w=world(mode,grief);Animal sheep=(Animal)unsafe.allocateInstance(Animal.class);sheep.initialize(w);sheep.infant=baby;
            set(sheep,AgeableMob.class,"age",baby?-24000:0);sheep.setSheared(true);
            GoalProbe goal=new GoalProbe(sheep);GoalSelector selector=new GoalSelector();selector.addGoal(5,goal);
            int zero=-1;
            for(w.frame=0;w.frame<45;w.frame++) {
                if(w.frame%2==0)selector.tick();else selector.tickRunningGoals(false);
                if(w.startFrame>=0 && zero<0 && goal.getEatAnimationTick()==0)zero=w.frame;
            }
            System.out.println("trace "+baby+" "+mode+" "+grief+" "+w.startFrame+" "+w.eatFrame+" "+zero+" "+w.writes+" "+sheep.isSheared()+" "+sheep.getAge()+" "+sheep.random.bound);
            if(mode==2 && grief)System.out.println("delay "+baby+" "+goal.delay(40)+" "+goal.delay(4)+" "+goal.delay(baby?50:1000));
        }
        World w=world(0,false);Animal sheep=(Animal)unsafe.allocateInstance(Animal.class);sheep.initialize(w);
        Person person=(Person)unsafe.allocateInstance(Person.class);set(person,Entity.class,"level",w);
        for(DyeColor dye:DyeColor.values())for(boolean shorn:new boolean[]{false,true})for(boolean baby:new boolean[]{false,true})for(boolean creative:new boolean[]{false,true}) {
            sheep.infant=baby;sheep.setColor(DyeColor.WHITE);sheep.setSheared(shorn);person.creative=creative;
            person.held=new ItemStack(BuiltInRegistries.ITEM.getValue(Identifier.parse("minecraft:"+dye.getSerializedName()+"_dye")),2);w.sounds=0;w.excluded=null;
            boolean accepted=person.interactOn(sheep,InteractionHand.MAIN_HAND,Vec3.ZERO).consumesAction();
            System.out.println("dye "+dye.getId()+" "+shorn+" "+baby+" "+creative+" "+accepted+" "+person.held.getCount()+" "+sheep.getColor().getId()+" "+w.sounds+" "+(w.excluded==person));
        }
        System.out.println("dye_sound "+BuiltInRegistries.SOUND_EVENT.getKey(SoundEvents.DYE_USE));
        for(DyeColor dye:DyeColor.values())System.out.println("dye_item "+BuiltInRegistries.ITEM.getId(BuiltInRegistries.ITEM.getValue(Identifier.parse("minecraft:"+dye.getSerializedName()+"_dye")))+" "+dye.getId());
        for(var state:Blocks.GRASS_BLOCK.getStateDefinition().getPossibleStates())System.out.println("grass_state "+Block.getId(state));
        System.out.println("grass "+Block.getId(Blocks.GRASS_BLOCK.defaultBlockState())+" "+Block.getId(Blocks.DIRT.defaultBlockState()));
    }
}
