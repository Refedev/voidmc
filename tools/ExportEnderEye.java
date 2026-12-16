import com.google.gson.Gson;
import java.lang.reflect.Field;
import java.nio.file.*;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.syncher.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.sounds.SoundSource;
import net.minecraft.util.RandomSource;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.projectile.EyeOfEnder;
import net.minecraft.world.item.Items;
import net.minecraft.world.phys.Vec3;

/** Sample 26.1's own targeting and steering, without a live level or client. */
public final class ExportEnderEye {
    static Field field(Class<?> owner, String name) throws Exception {
        var result=owner.getDeclaredField(name);
        result.setAccessible(true);
        return result;
    }

    static List<Double> xyz(Vec3 v) { return List.of(v.x, v.y, v.z); }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var data=new LinkedHashMap<String,Object>();
        var type=EntityType.EYE_OF_ENDER;
        data.put("entity",BuiltInRegistries.ENTITY_TYPE.getId(type));
        data.put("item",BuiltInRegistries.ITEM.getId(Items.ENDER_EYE));
        data.put("range",type.clientTrackingRange());
        data.put("interval",type.updateInterval());
        data.put("neutral",SoundSource.NEUTRAL.ordinal());
        data.put("height",(double)EntityType.PLAYER.getHeight());
        var key=(EntityDataAccessor<?>)field(EyeOfEnder.class,"DATA_ITEM_STACK").get(null);
        data.put("metadata",List.of(key.id(),EntityDataSerializers.getSerializedId(key.serializer())));
        var unsafe=(sun.misc.Unsafe)field(sun.misc.Unsafe.class,"theUnsafe").get(null);
        var eye=(EyeOfEnder)unsafe.allocateInstance(EyeOfEnder.class);
        field(Entity.class,"random").set(eye,RandomSource.create(42));
        var steer=EyeOfEnder.class.getDeclaredMethod("updateDeltaMovement",Vec3.class,Vec3.class,Vec3.class);
        steer.setAccessible(true);
        var cases=new ArrayList<Object>();
        for (var start:List.of(new Vec3(.5,64.89999997615814,.5),new Vec3(-13,52,19),
                                new Vec3(-1.125,12.25,-.5),new Vec3(-2.5,-12.5,20.25))) {
            var end=new Vec3(-1,-15,19);
            field(Entity.class,"position").set(eye,start);
            eye.signalTo(end);
            var target=(Vec3)field(EyeOfEnder.class,"target").get(eye);
            var frames=new ArrayList<Object>();
            Vec3 v=Vec3.ZERO, p=start;
            for (int tick=1; tick<=81; tick++) {
                p=p.add(v);
                v=(Vec3)steer.invoke(null,v,p,target);
                if(tick==1 || tick==2 || tick==17 || tick==40 || tick==80 || tick==81)
                    frames.add(List.of(tick, xyz(p), xyz(v)));
            }
            cases.add(List.of(xyz(start),xyz(end),xyz(target),frames));
        }
        data.put("cases",cases);
        Files.writeString(Path.of(args[0],"ender-eye.json"),new Gson().toJson(data));
    }
}
