import java.lang.reflect.*;
import java.util.*;
import com.mojang.authlib.GameProfile;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.*;
import net.minecraft.world.phys.Vec3;
import net.minecraft.tags.ItemTags;
import sun.misc.Unsafe;

public class SweepMathProbe {
    static class Probe extends Player {
        boolean ground;Vec3 known;ItemStack hand;
        Probe(){super(null,new GameProfile(UUID.randomUUID(),"probe"));}
        public net.minecraft.world.level.GameType gameMode(){return net.minecraft.world.level.GameType.SURVIVAL;}
        public boolean onGround(){return ground;}
        public float getSpeed(){return .1f;}
        public Vec3 getKnownMovement(){return known;}
        public ItemStack getItemInHand(net.minecraft.world.InteractionHand which){return hand;}
    }
    public static void main(String[] args)throws Exception {
        net.minecraft.SharedConstants.tryDetectVersion();net.minecraft.server.Bootstrap.bootStrap();
        Field uf=Unsafe.class.getDeclaredField("theUnsafe");uf.setAccessible(true);Unsafe u=(Unsafe)uf.get(null);
        Probe p=(Probe)u.allocateInstance(Probe.class);p.hand=(ItemStack)u.allocateInstance(ItemStack.class);
        Object holder=net.minecraft.core.registries.BuiltInRegistries.ITEM.wrapAsHolder(Items.IRON_SWORD);
        Field item=ItemStack.class.getDeclaredField("item");item.setAccessible(true);item.set(p.hand,holder);
        Field count=ItemStack.class.getDeclaredField("count");count.setAccessible(true);count.setInt(p.hand,1);
        Field tags=holder.getClass().getDeclaredField("tags");tags.setAccessible(true);
        tags.set(holder,Set.of(ItemTags.SWORDS));
        Method sweep=Player.class.getDeclaredMethod("isSweepAttack",boolean.class,boolean.class,boolean.class);sweep.setAccessible(true);
        for(int mask=0;mask<16;mask++)for(double distance:new double[]{0.,.24,.25,.25000001,.3}) {
            p.ground=(mask&8)==0;p.known=new Vec3(distance,0.,0.);
            System.out.println("sweep "+mask+" "+distance+" "+sweep.invoke(p,(mask&1)==0,(mask&2)!=0,(mask&4)!=0));
        }
        System.out.println("particle "+net.minecraft.core.registries.BuiltInRegistries.PARTICLE_TYPE.getId(net.minecraft.core.particles.ParticleTypes.SWEEP_ATTACK));
        System.out.println("movement "+Player.createAttributes().build().getValue(net.minecraft.world.entity.ai.attributes.Attributes.MOVEMENT_SPEED));
    }
}
