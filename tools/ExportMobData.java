/* Development-only registry/attribute bootstrap, no world/server/GUI. */
import java.nio.file.*;
import java.util.*;
import com.google.gson.GsonBuilder;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.Pose;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.monster.zombie.Zombie;

public final class ExportMobData {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion(); Bootstrap.bootStrap();
        var attributes = Zombie.createAttributes().build();
        var row = new LinkedHashMap<String,Object>();
        row.put("max_health", attributes.getBaseValue(Attributes.MAX_HEALTH));
        row.put("movement_speed", attributes.getBaseValue(Attributes.MOVEMENT_SPEED));
        row.put("attack_damage", attributes.getBaseValue(Attributes.ATTACK_DAMAGE));
        row.put("follow_range", attributes.getBaseValue(Attributes.FOLLOW_RANGE));
        row.put("armor", attributes.getBaseValue(Attributes.ARMOR));
        row.put("gravity", attributes.getBaseValue(Attributes.GRAVITY));
        row.put("jump_strength", attributes.getBaseValue(Attributes.JUMP_STRENGTH));
        row.put("step_height", attributes.getBaseValue(Attributes.STEP_HEIGHT));
        row.put("eye_height", EntityType.ZOMBIE.getDimensions().eyeHeight());
        Files.writeString(Path.of(args[0],"native-mob.json"), new GsonBuilder().setPrettyPrinting().create().toJson(row));
    }
}
