import net.minecraft.util.Mth;
import net.minecraft.world.item.BowItem;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

public class BowMathProbe {
    public static void main(String[] args) {
        net.minecraft.SharedConstants.tryDetectVersion();
        net.minecraft.server.Bootstrap.bootStrap();
        for (int t : new int[]{0,1,2,3,10,19,20,21,72000})
            System.out.println("power "+t+" "+BowItem.getPowerForTime(t));
        for (double x : new double[]{0.,Math.PI/2,-Math.PI/2,1.2345,-1.2345,1e20})
            System.out.println("trig "+x+" "+Mth.sin(x)+" "+Mth.cos(x));
        for (double[] v : new double[][]{{1,0,0},{-1,0,0},{.3,-.05,2.9}}) {
            float yaw=(float)(Mth.atan2(v[0],v[2])*57.2957763671875);
            float pitch=(float)(Mth.atan2(v[1],Math.hypot(v[0],v[2]))*57.2957763671875);
            System.out.println("rotation "+v[0]+" "+v[1]+" "+v[2]+" "+yaw+" "+pitch);
        }
        AABB box=new AABB(1,0,0,2,1,1);
        for (double x : new double[]{0,1,1.5,2,2.1}) {
            var result=box.clip(new Vec3(x,.5,.5),new Vec3(3,.5,.5));
            System.out.println("clip "+x+" "+(result.isPresent()?result.get().x:"none"));
        }
    }
}
