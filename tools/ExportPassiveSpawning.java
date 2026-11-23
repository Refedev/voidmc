/* Development-only controlled placement and color probes for Minecraft 26.1. */
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.tags.BiomeTags;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.TagKey;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.animal.sheep.SheepColorSpawnRules;
import net.minecraft.world.level.*;
import net.minecraft.world.level.biome.Biome;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.border.WorldBorder;
import net.minecraft.world.level.levelgen.LegacyRandomSource;

public class ExportPassiveSpawning {
    private static final BlockPos POS = BlockPos.ZERO;

    private static Set<Block> blocksInTag(String name, Set<String> active) throws Exception {
        if (!active.add(name)) throw new IllegalStateException("Cyclic block tag " + name);
        var id = Identifier.parse(name);
        var path = "data/" + id.getNamespace() + "/tags/block/" + id.getPath() + ".json";
        try (var reader = new InputStreamReader(Objects.requireNonNull(
                ExportPassiveSpawning.class.getClassLoader().getResourceAsStream(path)), StandardCharsets.UTF_8)) {
            var blocks = new HashSet<Block>();
            for (var value : JsonParser.parseReader(reader).getAsJsonObject().getAsJsonArray("values")) {
                var entry = value.isJsonObject() ? value.getAsJsonObject().get("id").getAsString() : value.getAsString();
                if (entry.startsWith("#")) blocks.addAll(blocksInTag(entry.substring(1), active));
                else blocks.add(BuiltInRegistries.BLOCK.getValue(Identifier.parse(entry)));
            }
            return blocks;
        } finally {
            active.remove(name);
        }
    }

    private static void bindTags() throws Exception {
        var tags = new HashMap<Block, List<TagKey<Block>>>();
        for (var tag : List.of(BlockTags.ANIMALS_SPAWNABLE_ON, BlockTags.MOOSHROOMS_SPAWNABLE_ON,
                BlockTags.PREVENT_MOB_SPAWNING_INSIDE, BlockTags.FIRE)) {
            for (var block : blocksInTag(tag.location().toString(), new HashSet<>())) {
                tags.computeIfAbsent(block, ignored -> new ArrayList<>()).add(tag);
            }
        }
        for (var entry : tags.entrySet()) {
            var holder = entry.getKey().builtInRegistryHolder();
            var method = holder.getClass().getDeclaredMethod("bindTags", Collection.class);
            method.setAccessible(true);
            method.invoke(holder, entry.getValue());
        }
    }

    private static ServerLevelAccessor level(BlockState floor, BlockState feet, BlockState head, int light) {
        var border = new WorldBorder();
        return (ServerLevelAccessor) Proxy.newProxyInstance(ExportPassiveSpawning.class.getClassLoader(),
            new Class<?>[]{ServerLevelAccessor.class}, (object, method, args) -> {
                var name = method.getName();
                if (name.equals("getBlockState") || name.equals("getFluidState")) {
                    var pos = (BlockPos) args[0];
                    var state = pos.equals(POS.below()) ? floor : pos.equals(POS) ? feet
                        : pos.equals(POS.above()) ? head : Blocks.AIR.defaultBlockState();
                    return name.equals("getBlockState") ? state : state.getFluidState();
                }
                if (name.equals("getRawBrightness") && (int) args[1] == 0) return light;
                if (name.equals("getWorldBorder")) return border;
                if (name.equals("getBlockEntity")) return null;
                throw new UnsupportedOperationException(name);
            });
    }

    private static class Draws extends LegacyRandomSource {
        final int[] draws;
        final List<Integer> bounds = new ArrayList<>();
        Draws(int... draws) { super(0); this.draws = draws; }
        @Override public int nextInt(int bound) {
            int index = bounds.size();
            bounds.add(bound);
            if (index >= draws.length || draws[index] < 0 || draws[index] >= bound) {
                throw new IllegalArgumentException("Unexpected draw " + bound + " at " + index);
            }
            return draws[index];
        }
    }

    @SuppressWarnings("unchecked")
    private static Holder<Biome> climate(String name) {
        return (Holder<Biome>) Proxy.newProxyInstance(ExportPassiveSpawning.class.getClassLoader(),
            new Class<?>[]{Holder.class}, (object, method, args) -> {
                if (method.getName().equals("is")) {
                    return name.equals("warm") && args[0].equals(BiomeTags.SPAWNS_WARM_VARIANT_FARM_ANIMALS)
                        || name.equals("cold") && args[0].equals(BiomeTags.SPAWNS_COLD_VARIANT_FARM_ANIMALS);
                }
                throw new UnsupportedOperationException(method.getName());
            });
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        bindTags();
        var out = Path.of(args[0]);
        var count = Block.BLOCK_STATE_REGISTRY.size();
        var air = Blocks.AIR.defaultBlockState();
        var creature = MobCategory.CREATURE;
        var log = new StringBuilder("category " + creature.getMaxInstancesPerChunk() + " "
            + creature.getDespawnDistance() + " " + creature.isFriendly() + " " + creature.isPersistent() + "\n");
        BuiltInRegistries.ENTITY_TYPE.stream().filter(type -> type.getCategory() == creature)
            .map(type -> BuiltInRegistries.ENTITY_TYPE.getKey(type).getPath()).sorted()
            .forEach(name -> log.append("member ").append(name).append('\n'));
        for (var type : List.of(EntityType.SHEEP, EntityType.PIG, EntityType.COW, EntityType.CHICKEN, EntityType.MOOSHROOM)) {
            var name = BuiltInRegistries.ENTITY_TYPE.getKey(type).getPath();
            if (SpawnPlacements.getPlacementType(type) != SpawnPlacementTypes.ON_GROUND || type.getCategory() != creature) {
                throw new IllegalStateException(name + " placement changed");
            }
            log.append("type ").append(name).append(' ').append(SpawnPlacements.getHeightmapType(type).name()).append('\n');
            byte[] empty = new byte[(count+7)/8];
            for (int id=0; id<count; id++) {
                var state = Block.BLOCK_STATE_REGISTRY.byId(id);
                if (NaturalSpawner.isValidEmptySpawnBlock(EmptyBlockGetter.INSTANCE, POS, state, state.getFluidState(), type)) {
                    empty[id>>>3] |= (byte) (1 << (id&7));
                }
                if ((state.is(BlockTags.ANIMALS_SPAWNABLE_ON) || state.is(BlockTags.MOOSHROOMS_SPAWNABLE_ON))
                        && SpawnPlacements.checkSpawnRules(type, level(state, air, air, 15), EntitySpawnReason.NATURAL, POS, new Draws())
                        && state.isValidSpawn(EmptyBlockGetter.INSTANCE, POS, type)) {
                    log.append("floor ").append(name).append(' ').append(id).append('\n');
                }
            }
            Files.write(out.resolve(name+".bin"), empty);
            for (var floor : List.of(Blocks.GRASS_BLOCK, Blocks.MYCELIUM, Blocks.STONE)) {
                for (int light=0; light<16; light++) {
                    var level = level(floor.defaultBlockState(), air, air, light);
                    log.append("rule ").append(name).append(' ').append(Block.getId(floor.defaultBlockState())).append(' ')
                        .append(light).append(' ').append(SpawnPlacements.checkSpawnRules(type, level, EntitySpawnReason.NATURAL, POS, new Draws()))
                        .append(' ').append(SpawnPlacements.isSpawnPositionOk(type, level, POS)).append('\n');
                }
            }
        }
        for (var climate : List.of("temperate", "warm", "cold")) {
            var biome = climate(climate);
            for (int i=0; i<100; i++) {
                var start = new Draws(i, 0);
                var color = SheepColorSpawnRules.getSheepColor(biome, start);
                if (start.bounds.getFirst() != 100) throw new IllegalStateException("Color list size changed");
                int size = start.bounds.size() > 1 ? start.bounds.get(1) : 0;
                var rare = color;
                if (size != 0) {
                    var most = SheepColorSpawnRules.getSheepColor(biome, new Draws(i, size-2));
                    if (most != color) throw new IllegalStateException("Common color range changed");
                    rare = SheepColorSpawnRules.getSheepColor(biome, new Draws(i, size-1));
                }
                log.append("color ").append(climate).append(' ').append(i).append(' ').append(color.getId())
                    .append(' ').append(size).append(' ').append(rare.getId()).append('\n');
            }
        }
        Files.writeString(out.resolve("native-passive.txt"), log.toString(), StandardCharsets.UTF_8);
    }
}
