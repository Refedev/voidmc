/* Development-only registry/constants and codec/math probes; no world/server. */
import java.nio.file.*;
import java.util.*;
import com.google.gson.GsonBuilder;
import com.mojang.serialization.Lifecycle;
import io.netty.buffer.Unpooled;
import io.netty.buffer.ByteBufUtil;
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.core.*;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.*;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.resources.*;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.world.entity.ai.attributes.*;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.item.enchantment.*;
import net.minecraft.world.damagesource.CombatRules;

public final class ExportLandingData {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var attrs=new TreeMap<String,Object>();
        for(var holder:List.of(Attributes.SAFE_FALL_DISTANCE,Attributes.FALL_DAMAGE_MULTIPLIER)) {
            var a=(RangedAttribute)holder.value();
            attrs.put(BuiltInRegistries.ATTRIBUTE.getKey(a).toString(),
                List.of(a.getDefaultValue(),a.getMinValue(),a.getMaxValue()));
        }
        var jump=new ArrayList<Object>();
        for(int amplifier=0;amplifier<2;amplifier++) {
            var row=new TreeMap<String,Object>();
            MobEffects.JUMP_BOOST.value().createModifiers(amplifier,(a,m)->
                row.put(BuiltInRegistries.ATTRIBUTE.getKey(a.value()).toString(),List.of(m.id().toString(),m.amount(),m.operation().id())));
            jump.add(row);
        }
        var lookup=VanillaRegistries.createLookup();
        var original=lookup.lookupOrThrow(Registries.ENCHANTMENT);
        var registry=new MappedRegistry<Enchantment>(Registries.ENCHANTMENT,Lifecycle.stable());
        var keys=List.of("protection","feather_falling");
        for(String name:keys) {
            var key=ResourceKey.create(Registries.ENCHANTMENT,Identifier.withDefaultNamespace(name));
            Registry.register(registry,key,original.getOrThrow(key).value());
        }
        registry.freeze();var access=new RegistryAccess.ImmutableRegistryAccess(List.of(registry));
        var fixtures=new ArrayList<Object>();
        for(String name:keys) {
            var holder=registry.getOrThrow(ResourceKey.create(Registries.ENCHANTMENT,Identifier.withDefaultNamespace(name)));
            var builder=new ItemEnchantments.Mutable(ItemEnchantments.EMPTY);builder.set(holder,4);
            var buf=new RegistryFriendlyByteBuf(Unpooled.buffer(),access);
            ItemEnchantments.STREAM_CODEC.encode(buf,builder.toImmutable());
            String hex=ByteBufUtil.hexDump(buf);
            if(ItemEnchantments.STREAM_CODEC.decode(buf).getLevel(holder)!=4)throw new IllegalStateException("codec roundtrip");
            fixtures.add(Map.of("registry_order",keys,"name",name,"level",4,"hex",hex));buf.release();
        }
        var math=new ArrayList<Object>();
        for(float protection:new float[]{0,3,12,20,80})
            math.add(List.of(17.0f,protection,CombatRules.getDamageAfterMagicAbsorb(17.0f,protection)));
        Files.writeString(Path.of(args[0]),new GsonBuilder().setPrettyPrinting().create().toJson(Map.of(
            "attributes",attrs,"jump_boost",jump,"enchantments_component_id",BuiltInRegistries.DATA_COMPONENT_TYPE.getId(DataComponents.ENCHANTMENTS),
            "codec_fixtures",fixtures,"magic_absorb_fixtures",math)));
    }
}
