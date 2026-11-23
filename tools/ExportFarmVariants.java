/* Controlled 26.1 variant selection, metadata codec and dye-mixing probes. */
import com.google.gson.JsonParser;
import com.mojang.serialization.Lifecycle;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.io.InputStreamReader;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.zip.ZipFile;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.*;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.syncher.*;
import net.minecraft.resources.*;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.dedicated.DedicatedServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.BiomeTags;
import net.minecraft.util.RandomSource;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.animal.chicken.Chicken;
import net.minecraft.world.entity.animal.cow.Cow;
import net.minecraft.world.entity.animal.pig.Pig;
import net.minecraft.world.entity.variant.*;
import net.minecraft.world.flag.FeatureFlagSet;
import net.minecraft.world.flag.FeatureFlags;
import net.minecraft.world.item.DyeColor;
import net.minecraft.world.item.crafting.*;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.ServerLevelAccessor;
import net.minecraft.world.level.biome.Biome;
import net.minecraft.world.level.levelgen.LegacyRandomSource;

public final class ExportFarmVariants {
    private static final List<String> VARIANTS = List.of("cold", "temperate", "warm");

    private static final class Draw extends LegacyRandomSource {
        boolean first;
        int count;
        Draw(boolean first) { super(0); this.first = first; }
        @Override public boolean nextBoolean() { count++; return first; }
    }

    private static final class ProbeWorld extends ServerLevel {
        Draw draw;
        RecipeManager recipes;
        ProbeWorld() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public RandomSource getRandom() { return draw; }
        @Override public RecipeManager recipeAccess() { return recipes; }
        @Override public FeatureFlagSet enabledFeatures() { return FeatureFlags.DEFAULT_FLAGS; }
    }

    private static void set(Object object, Class<?> owner, String name, Object value) throws Exception {
        var field = owner.getDeclaredField(name);
        field.setAccessible(true);
        field.set(object, value);
    }

    @SuppressWarnings({"rawtypes", "unchecked"})
    private static RegistryAccess registryAccess(HolderLookup.Provider lookup) {
        List<Registry<?>> registries = new ArrayList<>();
        var builtin = RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY);
        builtin.registries().forEach(entry -> registries.add(entry.value()));
        for (var source : lookup.listRegistries().toList()) {
            if (builtin.lookup(source.key()).isPresent()) continue;
            MappedRegistry registry = new MappedRegistry(source.key(), Lifecycle.stable());
            // Vanilla's captured configuration stores these three keys in this order.
            var values = source.listElements().sorted(Comparator.comparing(h -> h.key().identifier().toString())).toList();
            for (var holder : values) registry.register(holder.key(), holder.value(), RegistrationInfo.BUILT_IN);
            registries.add(registry.freeze());
        }
        return new RegistryAccess.ImmutableRegistryAccess(registries);
    }

    @SuppressWarnings("unchecked")
    private static Holder<Biome> climate(String name) {
        return (Holder<Biome>) Proxy.newProxyInstance(ExportFarmVariants.class.getClassLoader(),
            new Class<?>[]{Holder.class}, (object, method, args) -> {
                if (method.getName().equals("is")) {
                    return name.equals("warm") && args[0].equals(BiomeTags.SPAWNS_WARM_VARIANT_FARM_ANIMALS)
                        || name.equals("cold") && args[0].equals(BiomeTags.SPAWNS_COLD_VARIANT_FARM_ANIMALS);
                }
                throw new UnsupportedOperationException(method.getName());
            });
    }

    private static String name(Holder<?> holder) {
        return holder.unwrapKey().orElseThrow().identifier().getPath();
    }

    @SuppressWarnings("unchecked")
    private static <T extends PriorityProvider<SpawnContext, ?>> void variants(
            String kind, Class<?> livingClass, EntityType<? extends AgeableMob> type, ResourceKey<Registry<T>> registryKey,
            RegistryAccess access, ProbeWorld world, StringBuilder output) throws Exception {
        var field = livingClass.getDeclaredField("DATA_VARIANT_ID");
        field.setAccessible(true);
        var accessor = (EntityDataAccessor<Holder<T>>) field.get(null);
        var registry = access.lookupOrThrow(registryKey);
        output.append("field ").append(kind).append(' ').append(accessor.id()).append(' ')
              .append(EntityDataSerializers.getSerializedId(accessor.serializer())).append(' ')
              .append(registryKey.identifier()).append('\n');
        for (var variant : VARIANTS) {
            var holder = registry.getOrThrow(ResourceKey.create(registryKey, Identifier.withDefaultNamespace(variant)));
            var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), access);
            try {
                SynchedEntityData.DataValue.create(accessor, holder).write(buf);
                output.append("wire ").append(kind).append(' ').append(variant).append(' ')
                    .append(registry.getId(holder.value())).append(' ').append(ByteBufUtil.hexDump(buf)).append('\n');
                var roundTrip = SynchedEntityData.DataValue.read(buf, buf.readUnsignedByte());
                if (roundTrip.value() != holder || buf.readableBytes() != 0) throw new AssertionError("metadata round trip");
            } finally { buf.release(); }
            var context = new SpawnContext(BlockPos.ZERO, world, null, climate(variant));
            var actual = VariantUtils.selectVariantToSpawn(context, registryKey).orElseThrow();
            output.append("climate ").append(kind).append(' ').append(variant).append(' ').append(name(actual)).append('\n');
        }
        var first = type.create(world, EntitySpawnReason.BREEDING);
        var second = type.create(world, EntitySpawnReason.BREEDING);
        output.append("default ").append(kind).append(' ').append(name(first.getEntityData().get(accessor))).append('\n');
        for (var left : VARIANTS) for (var right : VARIANTS) {
            first.getEntityData().set(accessor, registry.getOrThrow(ResourceKey.create(registryKey, Identifier.withDefaultNamespace(left))));
            second.getEntityData().set(accessor, registry.getOrThrow(ResourceKey.create(registryKey, Identifier.withDefaultNamespace(right))));
            for (boolean pickFirst : new boolean[]{false, true}) {
                var draw = new Draw(pickFirst);
                set(first, Entity.class, "random", draw);
                var child = first.getBreedOffspring(world, second);
                if (child == null || draw.count != 1) throw new AssertionError("expected one native parent draw");
                output.append("inherit ").append(kind).append(' ').append(left).append(' ').append(right).append(' ')
                    .append(pickFirst).append(' ').append(name(child.getEntityData().get(accessor))).append('\n');
            }
        }
    }

    private static final class RecipeProbe extends RecipeManager {
        RecipeProbe(RegistryAccess access) { super(access); }

        void load(Path jar, RegistryAccess access, StringBuilder output) throws Exception {
            List<RecipeHolder<?>> recipes = new ArrayList<>();
            try (var zip = new ZipFile(jar.toFile())) {
                var entries = zip.stream().filter(entry -> !entry.isDirectory()
                    && entry.getName().startsWith("data/minecraft/recipe/") && entry.getName().endsWith(".json"))
                    .sorted(Comparator.comparing(e -> e.getName())).toList();
                for (var entry : entries) {
                    try (var reader = new InputStreamReader(zip.getInputStream(entry), StandardCharsets.UTF_8)) {
                        var recipe = JsonParser.parseReader(reader).getAsJsonObject();
                        if (!recipe.has("result") || !recipe.get("result").isJsonObject()) continue;
                        var result = recipe.getAsJsonObject("result");
                        if (!result.has("id") || !result.get("id").getAsString().endsWith("_dye")) continue;
                        var name = entry.getName().substring("data/minecraft/recipe/".length()).replaceFirst("\\.json$", "");
                        var id = ResourceKey.create(Registries.RECIPE, Identifier.withDefaultNamespace(name));
                        recipes.add(fromJson(id, recipe, access));
                        output.append("recipe ").append(entry.getName()).append('\n');
                    }
                }
            }
            apply(RecipeMap.create(recipes), null, null);
        }
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var lookup = VanillaRegistries.createLookup();
        for (var pending : BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup)) pending.apply();
        var access = registryAccess(lookup);
        var field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        var unsafe = (sun.misc.Unsafe) field.get(null);
        var world = (ProbeWorld) unsafe.allocateInstance(ProbeWorld.class);
        set(world, Level.class, "registryAccess", access);
        // The navigation constructor captures the server's debug supplier but does not use it here.
        set(world, ServerLevel.class, "server", unsafe.allocateInstance(DedicatedServer.class));
        world.draw = new Draw(true);
        var output = new StringBuilder();
        variants("pig", Pig.class, EntityType.PIG, Registries.PIG_VARIANT, access, world, output);
        variants("cow", Cow.class, EntityType.COW, Registries.COW_VARIANT, access, world, output);
        variants("chicken", Chicken.class, EntityType.CHICKEN, Registries.CHICKEN_VARIANT, access, world, output);
        var recipes = new RecipeProbe(access);
        var jar = Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        recipes.load(jar, access, output);
        world.recipes = recipes;
        for (var first : DyeColor.values()) {
            for (var second : DyeColor.values()) {
                for (boolean chooseFirst : new boolean[]{false, true}) {
                    world.draw = new Draw(chooseFirst);
                    var result = DyeColor.getMixedColor(world, first, second);
                    output.append("mix ").append(first.getId()).append(' ').append(second.getId()).append(' ')
                        .append(chooseFirst).append(' ').append(result.getId()).append(' ').append(world.draw.count).append('\n');
                }
            }
        }
        Files.writeString(Path.of(args[0]).resolve("native-variants.txt"), output.toString(), StandardCharsets.UTF_8);
    }
}
