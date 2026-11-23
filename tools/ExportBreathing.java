/* Replay Java 26.1 air counter and wire code without starting a client. */
import com.google.gson.Gson;
import com.mojang.authlib.GameProfile;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.lang.reflect.Proxy;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.function.Consumer;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Holder;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.game.ClientboundEntityEventPacket;
import net.minecraft.network.protocol.game.ClientboundSetEntityDataPacket;
import net.minecraft.network.syncher.*;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.util.RandomSource;
import net.minecraft.world.effect.*;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.ai.attributes.*;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.LiquidBlock;
import net.minecraft.world.level.material.Fluids;

public class ExportBreathing {
    private static List<Holder<MobEffect>> effects;

    private static class Probe extends Player {
        int air, effectMask, draws;
        double draw;
        AttributeInstance bonus;

        Probe() { super(null, new GameProfile(UUID.randomUUID(), "air-probe")); }
        @Override public GameType gameMode() { return GameType.SURVIVAL; }
        @Override public int getAirSupply() { return air; }
        @Override public AttributeInstance getAttribute(Holder<Attribute> attr) {
            return attr == Attributes.OXYGEN_BONUS ? bonus : super.getAttribute(attr);
        }
        @Override public boolean hasEffect(Holder<MobEffect> effect) {
            int index = effects.indexOf(effect);
            return index >= 0 && (effectMask & (1 << index)) != 0;
        }
        int drain(int value) { return decreaseAirSupply(value); }
        int refill(int value) { return increaseAirSupply(value); }
        boolean damages() { return shouldTakeDrowningDamage(); }
    }

    private static Field field(Class<?> owner, String name) throws Exception {
        Field field = owner.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    private static String wire(Consumer<RegistryFriendlyByteBuf> encode) {
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), RegistryAccess.EMPTY);
        try {
            encode.accept(buffer);
            return ByteBufUtil.hexDump(buffer);
        } finally {
            buffer.release();
        }
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        effects = List.of(MobEffects.WATER_BREATHING, MobEffects.CONDUIT_POWER, MobEffects.BREATH_OF_THE_NAUTILUS);
        Path out = Path.of(args[0]);
        var data = new LinkedHashMap<String,Object>();
        var unsafe = (sun.misc.Unsafe)field(sun.misc.Unsafe.class, "theUnsafe").get(null);
        var probe = (Probe)unsafe.allocateInstance(Probe.class);
        probe.setId(301);
        var random = (RandomSource)Proxy.newProxyInstance(RandomSource.class.getClassLoader(),
            new Class<?>[]{RandomSource.class}, (object, method, callArgs) -> {
                if (!method.getName().equals("nextDouble")) throw new IllegalStateException(method.toString());
                probe.draws++;
                return probe.draw;
            });
        field(Entity.class, "random").set(probe, random);
        var accessor = (EntityDataAccessor<Integer>)field(Entity.class, "DATA_AIR_SUPPLY_ID").get(null);
        data.put("metadata", List.of(accessor.id(), EntityDataSerializers.getSerializedId(accessor.serializer())));
        data.put("full_air", probe.getMaxAirSupply());
        data.put("drown_status", EntityEvent.DROWN_PARTICLES);
        var airFrames = new ArrayList<String>();
        for (int air : new int[]{299, -19, 0, 300}) {
            airFrames.add(wire(buf -> ClientboundSetEntityDataPacket.STREAM_CODEC.encode(buf,
                new ClientboundSetEntityDataPacket(301, List.of(SynchedEntityData.DataValue.create(accessor, air))))));
        }
        data.put("air_hex", airFrames);
        data.put("status_hex", wire(buf -> ClientboundEntityEventPacket.STREAM_CODEC.encode(buf,
            new ClientboundEntityEventPacket(probe, EntityEvent.DROWN_PARTICLES))));
        data.put("eye_heights", List.of((double)probe.getDefaultDimensions(Pose.STANDING).eyeHeight(),
            (double)probe.getDefaultDimensions(Pose.CROUCHING).eyeHeight(),
            (double)probe.getDefaultDimensions(Pose.SWIMMING).eyeHeight(),
            (double)probe.getDimensions(Pose.SLEEPING).eyeHeight()));
        var recoveries = new ArrayList<Object>();
        for (int air : new int[]{-21, -20, -19, -1, 0, 1, 295, 296, 297, 299, 300}) {
            probe.air = air;
            recoveries.add(List.of(air, probe.refill(air), probe.damages()));
        }
        data.put("recovery_cases", recoveries);
        var drains = new ArrayList<Object>();
        for (int amount : new int[]{0, 1, 2, 3, 255}) {
            probe.bonus = new AttributeInstance(Attributes.OXYGEN_BONUS, ignored -> {});
            probe.bonus.setBaseValue(amount);
            for (double draw : new double[]{0, .249999, .25, 1.0/3.0, .499999, .5, .75, .999999}) {
                probe.draw = draw;
                probe.draws = 0;
                drains.add(List.of(amount, draw, probe.drain(196), probe.draws));
            }
        }
        data.put("drain_cases", drains);
        var protection = new ArrayList<Object>();
        for (int mask = 0; mask < 8; mask++) {
            probe.effectMask = mask;
            protection.add(List.of(mask, MobEffectUtil.hasWaterBreathing(probe), MobEffectUtil.shouldEffectsRefillAirsupply(probe)));
        }
        data.put("protection_cases", protection);
        data.put("effects", effects.stream().map(effect -> BuiltInRegistries.MOB_EFFECT.getId(effect.value())).toList());

        int count = Block.BLOCK_STATE_REGISTRY.size();
        byte[] fluids = new byte[count];
        var bubbles = new ArrayList<Integer>();
        for (int id = 0; id < count; id++) {
            var state = Block.stateById(id);
            var fluid = state.getFluidState();
            if (Fluids.WATER.isSame(fluid.getType())) fluids[id] = (byte)fluid.getAmount();
            else if (Fluids.LAVA.isSame(fluid.getType())) fluids[id] = (byte)(8 + fluid.getAmount());
            else if (!fluid.isEmpty()) throw new IllegalStateException("Unexpected native fluid");
            if (state.is(Blocks.BUBBLE_COLUMN)) bubbles.add(id);
        }
        Files.write(out.resolve("native-fluids.bin"), fluids);
        data.put("bubbles", bubbles);
        var heights = new ArrayList<Object>();
        for (int level = 0; level < 16; level++) {
            var state = Blocks.WATER.defaultBlockState().setValue(LiquidBlock.LEVEL, level);
            for (Block upper : List.of(Blocks.AIR, Blocks.WATER, Blocks.LAVA)) {
                var getter = (BlockGetter)Proxy.newProxyInstance(BlockGetter.class.getClassLoader(),
                    new Class<?>[]{BlockGetter.class}, (object, method, callArgs) -> {
                        if (!method.getName().equals("getFluidState")) throw new IllegalStateException(method.toString());
                        return upper.defaultBlockState().getFluidState();
                    });
                heights.add(List.of(Block.getId(state), Block.getId(upper.defaultBlockState()),
                    (double)state.getFluidState().getHeight(getter, BlockPos.ZERO)));
            }
        }
        data.put("surface_cases", heights);
        var potions = new LinkedHashMap<Integer,Object>();
        for (String name : List.of("water_breathing", "long_water_breathing")) {
            var potion = BuiltInRegistries.POTION.getValue(Identifier.withDefaultNamespace(name));
            var effect = potion.getEffects().getFirst();
            if (potion.getEffects().size() != 1 || effect.getEffect() != MobEffects.WATER_BREATHING)
                throw new IllegalStateException("Unexpected native potion");
            int flags = (effect.isAmbient() ? 1 : 0) | (effect.isVisible() ? 2 : 0) | (effect.showIcon() ? 4 : 0);
            potions.put(BuiltInRegistries.POTION.getId(potion),
                List.of(BuiltInRegistries.MOB_EFFECT.getId(effect.getEffect().value()), effect.getAmplifier(), effect.getDuration(), flags));
        }
        data.put("potions", potions);
        Files.writeString(out.resolve("native-breathing.json"), new Gson().toJson(data));
    }
}
