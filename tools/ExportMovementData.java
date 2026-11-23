/* Development-only native constants; bootstrap registries, no world/server. */
import java.nio.file.*;
import java.util.*;
import com.google.gson.GsonBuilder;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.Avatar;
import net.minecraft.world.entity.EntityDimensions;
import net.minecraft.world.entity.Pose;
import net.minecraft.world.entity.ai.attributes.Attributes;

public final class ExportMovementData {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion(); Bootstrap.bootStrap();
        var field=Avatar.class.getDeclaredField("POSES");field.setAccessible(true);
        @SuppressWarnings("unchecked")
        var poses=(Map<Pose,EntityDimensions>)field.get(null);
        var dimensions=new TreeMap<String,List<Float>>();
        for(var entry:poses.entrySet())dimensions.put(entry.getKey().name().toLowerCase(Locale.ROOT),
            List.of(entry.getValue().width(),entry.getValue().height()));
        var defaults=Map.of("safe_fall_distance",Attributes.SAFE_FALL_DISTANCE.value().getDefaultValue(),
            "fall_damage_multiplier",Attributes.FALL_DAMAGE_MULTIPLIER.value().getDefaultValue(),
            "step_height",Attributes.STEP_HEIGHT.value().getDefaultValue());
        Files.writeString(Path.of(args[0]),new GsonBuilder().setPrettyPrinting().create()
            .toJson(Map.of("poses",dimensions,"attributes",defaults)));
    }
}
