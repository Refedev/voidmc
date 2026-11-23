/* Controlled Java 26.1 cauldron item exchanges using the native dispatchers. */
import com.mojang.authlib.GameProfile;
import io.netty.buffer.Unpooled;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.cauldron.*;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.*;
import net.minecraft.stats.Stat;
import net.minecraft.tags.FluidTags;
import net.minecraft.world.*;
import net.minecraft.world.attribute.*;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.player.*;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.item.*;
import net.minecraft.world.item.alchemy.*;
import net.minecraft.world.level.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.gameevent.GameEvent;
import net.minecraft.world.level.material.*;
import net.minecraft.world.phys.Vec3;

public final class ExportCauldrons {
    private static final BlockPos ORIGIN = new BlockPos(1, 64, -1);

    private static final class ProbeWorld extends ServerLevel {
        BlockState state;
        boolean submerged;
        EnvironmentAttributeSystem environment;
        String sound;
        int writes, events;

        ProbeWorld() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public EnvironmentAttributeSystem environmentAttributes() { return environment; }
        @Override public BlockState getBlockState(BlockPos position) {
            if (position.equals(ORIGIN)) return state;
            return (submerged && position.equals(ORIGIN.above()) ? Blocks.WATER : Blocks.AIR).defaultBlockState();
        }
        @Override public FluidState getFluidState(BlockPos position) { return getBlockState(position).getFluidState(); }
        @Override public boolean setBlock(BlockPos position, BlockState replacement, int flags) {
            if (!position.equals(ORIGIN)) throw new AssertionError(position);
            boolean changed = replacement != state;
            state = replacement;
            writes++;
            return changed;
        }
        @Override public void gameEvent(Holder<GameEvent> kind, Vec3 position, GameEvent.Context context) { events++; }
        @Override public void playSound(Entity source, BlockPos position, SoundEvent event, SoundSource category,
                                       float volume, float pitch) {
            sound = BuiltInRegistries.SOUND_EVENT.getKey(event) + " " + category.ordinal() + " " + volume + " " + pitch
                + " " + event.getRange(volume) + " " + (source == null);
        }
    }

    private static final class ProbePlayer extends Player {
        boolean creative;
        ItemStack hand;
        ProbeInventory bag;

        ProbePlayer(Level world) { super(world, new GameProfile(new UUID(0L, 0L), "Probe")); }
        @Override public GameType gameMode() { return creative ? GameType.CREATIVE : GameType.SURVIVAL; }
        @Override public boolean hasInfiniteMaterials() { return creative; }
        @Override public Inventory getInventory() { return bag; }
        @Override public void setItemInHand(InteractionHand which, ItemStack value) { hand=value; }
        @Override public void awardStat(Identifier stat) {}
        @Override public void awardStat(Stat<?> stat) {}
    }

    private static final class ProbeInventory extends Inventory {
        ItemStack product;
        ProbeInventory(Player player) { super(player, new EntityEquipment()); }
        @Override public boolean contains(ItemStack item) { return product != null && ItemStack.isSameItemSameComponents(product, item); }
        @Override public boolean add(ItemStack item) { product=item.copy();item.setCount(0);return true; }
    }

    private static String key(ItemStack item) {
        if (item == null || item.isEmpty()) return "- 0";
        return BuiltInRegistries.ITEM.getKey(item.getItem()) + " " + item.getCount();
    }

    private record Target(BlockState state, CauldronInteraction.Dispatcher rules) {}
    private record Sample(String name, PotionContents contents) {}

    private static String hex(RegistryFriendlyByteBuf buffer) {
        byte[] raw = new byte[buffer.writerIndex()];
        buffer.getBytes(0, raw);
        buffer.clear();
        return HexFormat.of().formatHex(raw);
    }

    private static ItemStack potion(PotionContents contents) {
        var item = new ItemStack(Items.POTION);
        item.set(DataComponents.POTION_CONTENTS, contents);
        return item;
    }

    private static void exportPotionData(Path output, List<Sample> samples, List<ItemStack> inputs,
                                         List<Target> states, MobEffectInstance speed) throws Exception {
        var lines = new ArrayList<String>();
        lines.add("component " + BuiltInRegistries.DATA_COMPONENT_TYPE.getId(DataComponents.POTION_CONTENTS));
        lines.add("effects " + BuiltInRegistries.MOB_EFFECT.size());
        for (var value : BuiltInRegistries.POTION) {
            int id = BuiltInRegistries.POTION.getId(value);
            lines.add("potion " + id + " " + BuiltInRegistries.POTION.getKey(value));
        }
        for (int index=0;index<inputs.size();index++) {
            var item = inputs.get(index);
            lines.add("item " + index + " " + BuiltInRegistries.ITEM.getId(item.getItem()) + " " + key(item));
        }
        for (var target : states) {
            var block = target.state();
            lines.add("state " + Block.getId(block) + " " + BuiltInRegistries.BLOCK.getKey(block.getBlock())
                + " " + (block.hasProperty(LayeredCauldronBlock.LEVEL) ? block.getValue(LayeredCauldronBlock.LEVEL) : 0)
                + " " + block.getFluidState().isEmpty());
        }
        var access = new RegistryAccess.ImmutableRegistryAccess(List.of(BuiltInRegistries.ITEM, BuiltInRegistries.POTION,
            BuiltInRegistries.MOB_EFFECT, BuiltInRegistries.DATA_COMPONENT_TYPE));
        var buffer = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
        try {
            for (var sample : samples) {
                var value = sample.contents();
                PotionContents.STREAM_CODEC.encode(buffer, value);
                var payload = hex(buffer);
                ItemStack.OPTIONAL_STREAM_CODEC.encode(buffer, potion(value));
                var trusted = hex(buffer);
                ItemStack.OPTIONAL_UNTRUSTED_STREAM_CODEC.encode(buffer, potion(value));
                var untrusted = hex(buffer);
                lines.add("codec " + sample.name() + " " + value.is(Potions.WATER) + " " + payload + " " + trusted + " " + untrusted);
            }
            buffer.writeBoolean(true);
            Potion.STREAM_CODEC.encode(buffer, Potions.WATER);
            buffer.writeBoolean(false);
            buffer.writeVarInt(1);
            MobEffectInstance.STREAM_CODEC.encode(buffer, speed);
            buffer.writeBoolean(false);
            String nested = hex(buffer);
            buffer.writeBytes(HexFormat.of().parseHex(nested));
            var decoded = PotionContents.STREAM_CODEC.decode(buffer);
            if (buffer.isReadable()) throw new AssertionError("unconsumed potion bytes");
            buffer.clear();
            PotionContents.STREAM_CODEC.encode(buffer, decoded);
            lines.add("canonical " + nested + " " + hex(buffer));
        } finally {
            buffer.release();
        }

        int count = Block.BLOCK_STATE_REGISTRY.size();
        byte[] water = new byte[(count+7)/8];
        for (int id=0;id<count;id++) {
            if (Block.stateById(id).getFluidState().is(FluidTags.WATER)) water[id>>3] |= (byte)(1 << (id&7));
        }
        var lava = Blocks.LAVA.getStateDefinition().getPossibleStates().stream().map(Block::getId).sorted().toList();
        lines.add("lava " + lava.getFirst() + " " + lava.getLast());
        Files.write(output.resolve("cauldron-metadata.txt"), lines);
        Files.write(output.resolve("cauldron-water.bin"), water);
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var holder = BuiltInRegistries.FLUID.wrapAsHolder(Fluids.WATER);
        var bind = holder.getClass().getDeclaredMethod("bindTags", Collection.class);
        bind.setAccessible(true);
        bind.invoke(holder, List.of(FluidTags.WATER));
        bind.invoke(BuiltInRegistries.FLUID.wrapAsHolder(Fluids.FLOWING_WATER), List.of(FluidTags.WATER));
        var access = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        access.setAccessible(true);
        var unsafe = (sun.misc.Unsafe) access.get(null);
        var world = (ProbeWorld) unsafe.allocateInstance(ProbeWorld.class);
        var actor = (ProbePlayer) unsafe.allocateInstance(ProbePlayer.class);
        actor.bag = new ProbeInventory(actor);
        var states = new ArrayList<Target>();
        states.add(new Target(Blocks.CAULDRON.defaultBlockState(), CauldronInteractions.EMPTY));
        states.add(new Target(Blocks.LAVA_CAULDRON.defaultBlockState(), CauldronInteractions.LAVA));
        for (int level = 1; level <= 3; level++) {
            states.add(new Target(Blocks.WATER_CAULDRON.defaultBlockState().setValue(LayeredCauldronBlock.LEVEL, level),
                                  CauldronInteractions.WATER));
            states.add(new Target(Blocks.POWDER_SNOW_CAULDRON.defaultBlockState().setValue(LayeredCauldronBlock.LEVEL, level),
                                  CauldronInteractions.POWDER_SNOW));
        }
        var hidden = new MobEffectInstance(MobEffects.SPEED, -1, 1, true, false, true);
        var speed = new MobEffectInstance(MobEffects.SPEED, 120, 2, false, true, false, hidden);
        var samples = List.of(new Sample("water", new PotionContents(Potions.WATER)),
            new Sample("healing", new PotionContents(Potions.HEALING)),
            new Sample("tinted", new PotionContents(Optional.of(Potions.WATER), Optional.of(0x543210), List.of(), Optional.of("spring"))),
            new Sample("added_effect", new PotionContents(Optional.of(Potions.WATER), Optional.empty(), List.of(speed), Optional.empty())),
            new Sample("empty", PotionContents.EMPTY),
            new Sample("no_base", new PotionContents(Optional.empty(), Optional.of(-2), List.of(speed), Optional.of("örnek"))));
        var inputs = new ArrayList<>(List.of(new ItemStack(Items.BUCKET), new ItemStack(Items.BUCKET, 16),
            new ItemStack(Items.WATER_BUCKET), new ItemStack(Items.LAVA_BUCKET), new ItemStack(Items.POWDER_SNOW_BUCKET),
            new ItemStack(Items.GLASS_BOTTLE), new ItemStack(Items.GLASS_BOTTLE, 16)));
        for (var sample : samples) inputs.add(potion(sample.contents()));
        var output = new ArrayList<String>();
        var hand = InteractionHand.OFF_HAND;
        for (boolean hot : new boolean[]{false, true}) {
            var env = EnvironmentAttributeMap.builder().set(EnvironmentAttributes.WATER_EVAPORATES, hot).build();
            world.environment = EnvironmentAttributeSystem.builder().addConstantLayer(env).build();
            for (boolean underwater : new boolean[]{false, true}) for (boolean creative : new boolean[]{false, true}) {
                world.submerged = underwater;
                actor.creative = creative;
                for (var target : states) for (int index=0; index<inputs.size(); index++) {
                    world.state = target.state();
                    world.sound = "-";
                    world.writes = world.events = 0;
                    actor.bag.product = null;
                    actor.hand = inputs.get(index).copy();
                    var result = target.rules().get(actor.hand).interact(world.state, world, ORIGIN, actor, hand, actor.hand);
                    String outcome = result == InteractionResult.SUCCESS ? "success" : result == InteractionResult.CONSUME
                        ? "consume" : result.getClass().getSimpleName();
                    output.add(hot + " " + underwater + " " + creative + " " + Block.getId(target.state()) + " " + index
                        + " " + outcome + " " + Block.getId(world.state) + " " + key(actor.hand) + " " + key(actor.bag.product)
                        + " " + world.writes + " " + world.events + " " + world.sound);
                }
            }
        }
        var directory = Path.of(args[0]);
        Files.write(directory.resolve("native-cauldron-cases.txt"), output);
        exportPotionData(directory, samples, inputs, states, speed);
    }
}
