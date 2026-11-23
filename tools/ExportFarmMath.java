import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.AgeableMob;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.attributes.DefaultAttributes;
public class ExportFarmMath {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var jar=java.nio.file.Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        var hash=java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(java.nio.file.Files.readAllBytes(jar)));
        if(!hash.equals("bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840"))throw new AssertionError(hash);
        System.out.println("jar "+hash);
        for(var type:java.util.List.of(EntityType.PIG,EntityType.COW,EntityType.MOOSHROOM,EntityType.SHEEP,EntityType.CHICKEN))
            System.out.println("animal "+BuiltInRegistries.ENTITY_TYPE.getKey(type)+" "+
                DefaultAttributes.getSupplier(type).getBaseValue(Attributes.MOVEMENT_SPEED)+" "+
                DefaultAttributes.getSupplier(type).getBaseValue(Attributes.MAX_HEALTH)+" "+
                DefaultAttributes.getSupplier(type).getBaseValue(Attributes.STEP_HEIGHT)+" "+
                DefaultAttributes.getSupplier(type).getBaseValue(Attributes.JUMP_STRENGTH));
        for(int ticks:new int[]{0,1,19,20,99,199,200,5999,6000,12000,23999,24000})
            System.out.println("feed "+ticks+" "+AgeableMob.getSpeedUpSecondsWhenFeeding(ticks));
    }
}
