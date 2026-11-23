import java.lang.reflect.*;
import java.util.*;
import com.mojang.authlib.GameProfile;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.animal.sheep.Sheep;
import net.minecraft.world.entity.monster.zombie.Zombie;
import net.minecraft.world.entity.player.*;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.*;
import net.minecraft.world.level.GameType;
import net.minecraft.network.syncher.*;
import net.minecraft.sounds.*;
import sun.misc.Unsafe;

public class ExportAnimalProducts {
    static Unsafe unsafe;
    static void set(Object actor,Class<?> owner,String name,Object value)throws Exception {
        Field f=owner.getDeclaredField(name);f.setAccessible(true);f.set(actor,value);
    }
    static class ProbePlayer extends Player {
        boolean creative;FakeInventory inventory;int dropped;
        ProbePlayer(){super(null,new GameProfile(UUID.randomUUID(),"probe"));}
        public GameType gameMode(){return creative?GameType.CREATIVE:GameType.SURVIVAL;}
        public boolean hasInfiniteMaterials(){return creative;}
        public Inventory getInventory(){return inventory;}
        public ItemEntity drop(ItemStack item,boolean scatter){dropped+=item.getCount();return null;}
    }
    static class FakeInventory extends Inventory {
        boolean contains,room;int added;
        FakeInventory(Player player){super(player,new EntityEquipment());}
        public boolean contains(ItemStack item){return contains;}
        public boolean add(ItemStack item){if(!room)return false;added+=item.getCount();item.setCount(0);return true;}
    }
    static class ProbeSheep extends Sheep {
        boolean infant;
        ProbeSheep(){super(EntityType.SHEEP,null);}
        public boolean isBaby(){return infant;}
        public boolean isAlive(){return true;}
        public void onSyncedDataUpdated(EntityDataAccessor<?> key){}
        @SuppressWarnings({"rawtypes","unchecked"})
        void initialize()throws Exception {
            set(this,Entity.class,"type",EntityType.SHEEP);
            var builder=new SynchedEntityData.Builder(this);
            String[] base={"DATA_SHARED_FLAGS_ID","DATA_AIR_SUPPLY_ID","DATA_CUSTOM_NAME","DATA_CUSTOM_NAME_VISIBLE",
                           "DATA_SILENT","DATA_NO_GRAVITY","DATA_POSE","DATA_TICKS_FROZEN"};
            Object[] values={(byte)0,300,Optional.empty(),false,false,false,Pose.STANDING,0};
            for(int i=0;i<base.length;i++) {
                Field f=Entity.class.getDeclaredField(base[i]);f.setAccessible(true);
                builder.define((EntityDataAccessor)f.get(null),values[i]);
            }
            defineSynchedData(builder);set(this,Entity.class,"entityData",builder.build());
        }
    }
    static class ProbeZombie extends Zombie {
        boolean infant;
        ProbeZombie(){super(EntityType.ZOMBIE,null);}
        public boolean isBaby(){return infant;}
        public ItemStack getItemBySlot(EquipmentSlot slot){return ItemStack.EMPTY;}
        int xp(){return getBaseExperienceReward(null);}
    }
    public static void main(String[] args)throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var jar=java.nio.file.Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        var hash=java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(java.nio.file.Files.readAllBytes(jar)));
        if(!hash.equals("bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840"))throw new AssertionError(hash);
        System.out.println("jar "+hash);
        var lookup=VanillaRegistries.createLookup();
        for(var pending:BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup))pending.apply();
        System.out.println("shears_damage "+new ItemStack(Items.SHEARS).getMaxDamage());
        Field uf=Unsafe.class.getDeclaredField("theUnsafe");uf.setAccessible(true);unsafe=(Unsafe)uf.get(null);
        ProbePlayer player=(ProbePlayer)unsafe.allocateInstance(ProbePlayer.class);
        for(boolean creative:new boolean[]{false,true})for(int count:new int[]{1,2})for(boolean owned:new boolean[]{false,true})for(boolean room:new boolean[]{false,true}) {
            player.creative=creative;player.dropped=0;player.inventory=new FakeInventory(player);
            player.inventory.contains=owned;player.inventory.room=room;
            ItemStack input=new ItemStack(Items.BUCKET,count);
            ItemStack result=ItemUtils.createFilledResult(input,player,new ItemStack(Items.MILK_BUCKET));
            System.out.println("filled "+creative+" "+count+" "+owned+" "+room+" "+BuiltInRegistries.ITEM.getKey(result.getItem())+" "+result.getCount()+" "+input.getCount()+" "+player.inventory.added+" "+player.dropped);
        }
        ProbeSheep sheep=(ProbeSheep)unsafe.allocateInstance(ProbeSheep.class);sheep.initialize();
        Field wool=Sheep.class.getDeclaredField("DATA_WOOL_ID");wool.setAccessible(true);
        System.out.println("wool_key "+((EntityDataAccessor<?>)wool.get(null)).id()+" "+EntityDataSerializers.getSerializedId(EntityDataSerializers.BYTE));
        for(DyeColor color:DyeColor.values()) {
            System.out.println("color "+color.getId()+" "+color.getSerializedName());
            for(boolean shorn:new boolean[]{false,true})for(boolean baby:new boolean[]{false,true}) {
                sheep.infant=baby;sheep.setColor(color);sheep.setSheared(shorn);
                System.out.println("sheep "+color.getId()+" "+shorn+" "+baby+" "+sheep.getColor().getId()+" "+sheep.isSheared()+" "+sheep.readyForShearing());
            }
        }
        ProbeZombie zombie=(ProbeZombie)unsafe.allocateInstance(ProbeZombie.class);
        for(boolean baby:new boolean[]{false,true}) {
            zombie.infant=baby;set(zombie,Mob.class,"xpReward",5);
            System.out.println("zombie_xp "+baby+" "+zombie.xp()+" "+zombie.shouldDropExperience());
        }
        for(var sound:List.of(SoundEvents.COW_MILK,SoundEvents.MOOSHROOM_MILK,SoundEvents.SHEEP_SHEAR))
            System.out.println("sound "+BuiltInRegistries.SOUND_EVENT.getKey(sound));
        System.out.println("category "+SoundSource.PLAYERS.ordinal()+" "+SoundSource.NEUTRAL.ordinal());
    }
}
