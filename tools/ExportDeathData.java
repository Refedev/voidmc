/* Development-only native constants/vanishing check; no level/server/GUI. */
import java.nio.file.*;
import java.util.*;
import com.google.gson.GsonBuilder;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.Registries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.resources.*;
import net.minecraft.world.entity.*;
import net.minecraft.world.item.*;
import net.minecraft.world.item.enchantment.*;

public final class ExportDeathData {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var field=Avatar.class.getDeclaredField("POSES");field.setAccessible(true);
        @SuppressWarnings("unchecked") var poses=(Map<Pose,EntityDimensions>)field.get(null);
        var eyes=new TreeMap<String,Float>();
        for(var entry:poses.entrySet())eyes.put(entry.getKey().name().toLowerCase(Locale.ROOT),entry.getValue().eyeHeight());
        var lookup=VanillaRegistries.createLookup();
        var holder=lookup.lookupOrThrow(Registries.ENCHANTMENT).getOrThrow(
            ResourceKey.create(Registries.ENCHANTMENT,Identifier.withDefaultNamespace("vanishing_curse")));
        // Registry bootstrap has no bound item default components. Inspect the
        // native enchantment definition predicate used by EnchantmentHelper;
        // do not fabricate a world or claim a native ItemStack death execution.
        var protection=lookup.lookupOrThrow(Registries.ENCHANTMENT).getOrThrow(
            ResourceKey.create(Registries.ENCHANTMENT,Identifier.withDefaultNamespace("protection")));
        boolean plain=protection.value().effects().has(EnchantmentEffectComponents.PREVENT_EQUIPMENT_DROP);
        boolean cursed=holder.value().effects().has(EnchantmentEffectComponents.PREVENT_EQUIPMENT_DROP);
        var xp=new ArrayList<Object>();
        // Java integer arithmetic fixture for the statically inspected method;
        // does not execute Player.getBaseExperienceReward or a native level.
        for(int level:new int[]{0,1,14,15,100,1000000000,Integer.MAX_VALUE})
            xp.add(List.of(level,Math.min(level*7,100),Math.max(0,Math.min(level*7,100))));
        Files.writeString(Path.of(args[0]),new GsonBuilder().setPrettyPrinting().create().toJson(Map.of(
            "eye_heights",eyes,"native_vanishing_definition",Map.of("protection",plain,"vanishing_curse",cursed),"java_xp_arithmetic",xp)));
    }
}
