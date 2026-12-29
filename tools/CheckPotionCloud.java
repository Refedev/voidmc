/** Run against the local 26.1 client jar and its launcher libraries. */
import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.world.entity.AreaEffectCloud;
import net.minecraft.world.entity.EntityType;

class CheckPotionCloud {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var keyField = net.minecraft.world.entity.projectile.arrow.Arrow.class.getDeclaredField("ID_EFFECT_COLOR");
        keyField.setAccessible(true);
        var color = (EntityDataAccessor<?>) keyField.get(null);
        System.out.println("arrow color " + color.id() + " " + EntityDataSerializers.getSerializedId(color.serializer()));
        System.out.println("spectral " + BuiltInRegistries.ENTITY_TYPE.getId(EntityType.SPECTRAL_ARROW));
        // Items.<clinit> registers POTION_DURATION_SCALE = 0.125f for TIPPED_ARROW.
        var splash = EntityType.SPLASH_POTION;
        System.out.println("splash " + splash.getWidth() + " x " + splash.getHeight());
        var mixed = new net.minecraft.world.item.alchemy.PotionContents(
            net.minecraft.world.item.alchemy.Potions.TURTLE_MASTER);
        System.out.printf("turtle_master %08x%n", mixed.getColor());
        var effects = BuiltInRegistries.MOB_EFFECT;
        for (var effect : effects)
            System.out.printf("%d %s %06x%n", effects.getId(effect), effects.getKey(effect), effect.getColor() & 0xffffff);
        var buffer = new net.minecraft.network.RegistryFriendlyByteBuf(
            io.netty.buffer.Unpooled.buffer(),
            net.minecraft.core.RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY));
        try {
            var particle = net.minecraft.core.particles.ColorParticleOption.create(
                net.minecraft.core.particles.ParticleTypes.ENTITY_EFFECT, 0xff123456);
            EntityDataSerializers.PARTICLE.codec().encode(buffer, particle);
            System.out.println("wire " + io.netty.buffer.ByteBufUtil.hexDump(buffer));
        } finally {
            buffer.release();
        }
        var type = EntityType.AREA_EFFECT_CLOUD;
        System.out.println("cloud " + BuiltInRegistries.ENTITY_TYPE.getId(type) + " height " + type.getHeight());
        for (var key : new String[]{"DATA_RADIUS", "DATA_WAITING", "DATA_PARTICLE"}) {
            var field = AreaEffectCloud.class.getDeclaredField(key);
            field.setAccessible(true);
            var data = (EntityDataAccessor<?>) field.get(null);
            System.out.println(key + " " + data.id() + " " + EntityDataSerializers.getSerializedId(data.serializer()));
        }
    }
}
