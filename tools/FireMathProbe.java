import java.lang.reflect.*;
import java.util.*;
import com.mojang.authlib.GameProfile;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.player.Abilities;
import net.minecraft.world.entity.ai.attributes.Attribute;
import net.minecraft.core.Holder;
import sun.misc.Unsafe;
public class FireMathProbe {
    static class Probe extends Player {
        double factor;
        Probe(){super(null,new GameProfile(UUID.randomUUID(),"probe"));}
        public net.minecraft.world.level.GameType gameMode(){return net.minecraft.world.level.GameType.SURVIVAL;}
        public double getAttributeValue(Holder<Attribute> kind){return factor;}
        public void clearFreeze(){}
    }
    public static void main(String[] args)throws Exception {
        net.minecraft.SharedConstants.tryDetectVersion();net.minecraft.server.Bootstrap.bootStrap();
        Field uf=Unsafe.class.getDeclaredField("theUnsafe");uf.setAccessible(true);Unsafe u=(Unsafe)uf.get(null);
        Probe p=(Probe)u.allocateInstance(Probe.class);Abilities abilities=new Abilities();
        Field field=Player.class.getDeclaredField("abilities");field.setAccessible(true);field.set(p,abilities);
        for(double factor:new double[]{0.,.3999999761581421,1.,1.3})for(float sec:new float[]{0.f,.049f,.05f,.099f,1.f,4.f,8.f}) {
            p.factor=factor;p.setRemainingFireTicks(0);p.igniteForSeconds(sec);
            System.out.println("ignite "+sec+" "+factor+" "+p.getRemainingFireTicks());
        }
        p.factor=1.;p.setRemainingFireTicks(100);p.igniteForSeconds(4f);System.out.println("extend "+p.getRemainingFireTicks());
        abilities.invulnerable=true;p.setRemainingFireTicks(0);p.igniteForSeconds(8f);System.out.println("creative "+p.getRemainingFireTicks());
        var registry=net.minecraft.core.registries.BuiltInRegistries.ENTITY_TYPE;
        for(var type:registry)if(type.fireImmune())System.out.println("immune "+registry.getKey(type));
    }
}
