import java.lang.reflect.*;
import java.util.UUID;
import com.mojang.authlib.GameProfile;
import net.minecraft.core.Holder;
import net.minecraft.world.entity.ai.attributes.Attribute;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.decoration.ArmorStand;
import sun.misc.Unsafe;

public class MeleeMathProbe {
    static class ProbePlayer extends Player {
        boolean ground,climb,water,blind,passenger,sprint;
        double speed;
        ProbePlayer() { super(null,new GameProfile(UUID.randomUUID(),"probe")); }
        public net.minecraft.world.level.GameType gameMode(){return net.minecraft.world.level.GameType.SURVIVAL;}
        public boolean isSpectator(){return false;}
        public boolean isCreative(){return false;}
        public boolean onGround(){return ground;}
        public boolean onClimbable(){return climb;}
        public boolean isInWater(){return water;}
        public boolean isMobilityRestricted(){return blind;}
        public boolean isPassenger(){return passenger;}
        public boolean isSprinting(){return sprint;}
        public double getAttributeValue(Holder<Attribute> attribute){return speed;}
        void fall(double v){fallDistance=v;}
    }
    public static void main(String[] args) throws Exception {
        net.minecraft.SharedConstants.tryDetectVersion();net.minecraft.server.Bootstrap.bootStrap();
        System.out.println("actions "+net.minecraft.network.protocol.game.ServerboundPlayerCommandPacket.Action.START_SPRINTING.ordinal()+" "+net.minecraft.network.protocol.game.ServerboundPlayerCommandPacket.Action.STOP_SPRINTING.ordinal());
        Field uf=Unsafe.class.getDeclaredField("theUnsafe");uf.setAccessible(true);Unsafe u=(Unsafe)uf.get(null);
        ProbePlayer p=(ProbePlayer)u.allocateInstance(ProbePlayer.class);
        ArmorStand target=(ArmorStand)u.allocateInstance(ArmorStand.class);
        Class<?> owner=Player.class;Field tick=null;
        while(owner!=null) {
            try { tick=owner.getDeclaredField("attackStrengthTicker");break; }
            catch(NoSuchFieldException missing) { owner=owner.getSuperclass(); }
        }
        if(tick==null)throw new IllegalStateException("native attack counter missing");tick.setAccessible(true);
        Method scale=Player.class.getDeclaredMethod("baseDamageScaleFactor");scale.setAccessible(true);
        Method crit=Player.class.getDeclaredMethod("canCriticalAttack",net.minecraft.world.entity.Entity.class);crit.setAccessible(true);
        for(double speed:new double[]{4.,1.6,.8})for(int ticks:new int[]{0,1,2,5,10,11,12,20}) {
            p.speed=speed;tick.setInt(p,ticks);
            System.out.println("charge "+speed+" "+ticks+" "+p.getAttackStrengthScale(.5f)+" "+scale.invoke(p));
        }
        for(int bits=0;bits<64;bits++) {
            p.fall(1);p.ground=(bits&1)!=0;p.climb=(bits&2)!=0;p.water=(bits&4)!=0;
            p.blind=(bits&8)!=0;p.passenger=(bits&16)!=0;p.sprint=(bits&32)!=0;
            System.out.println("critical "+bits+" "+crit.invoke(p,target));
        }
        p.ground=p.climb=p.water=p.blind=p.passenger=p.sprint=false;p.fall(0);
        System.out.println("fallzero "+crit.invoke(p,target));
    }
}
