/* Development-only 26.1 block metadata exporter. No server, world or GUI. */
import java.io.*;
import java.nio.file.*;
import java.util.*;
import com.google.gson.GsonBuilder;
import io.netty.buffer.Unpooled;
import net.minecraft.SharedConstants;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.levelgen.Heightmap;
import net.minecraft.world.level.lighting.LightEngine;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.shapes.Shapes;
import net.minecraft.world.phys.shapes.VoxelShape;

public final class ExportLightData {
    private static final List<VoxelShape> FACES = new ArrayList<>();
    private static final Map<String, Integer> FACE_KEYS = new LinkedHashMap<>();
    private static final List<IdentityHashMap<VoxelShape, Integer>> FACE_CACHE =
        List.of(new IdentityHashMap<>(), new IdentityHashMap<>(), new IdentityHashMap<>());

    private static int faceId(VoxelShape original, Direction.Axis axis) {
        var cache = FACE_CACHE.get(axis.ordinal());
        Integer cached = cache.get(original);
        if (cached != null) return cached;
        VoxelShape normalized = Shapes.empty();
        for (AABB box : original.toAabbs()) {
            double a, b, c, d;
            if (axis == Direction.Axis.X) {
                a = box.minY; b = box.minZ; c = box.maxY; d = box.maxZ;
            } else if (axis == Direction.Axis.Y) {
                a = box.minX; b = box.minZ; c = box.maxX; d = box.maxZ;
            } else {
                a = box.minX; b = box.minY; c = box.maxX; d = box.maxY;
            }
            normalized = Shapes.or(normalized, Shapes.box(a, b, 0, c, d, 1));
        }
        normalized = normalized.optimize();
        List<String> boxes = new ArrayList<>();
        for (AABB box : normalized.toAabbs()) {
            boxes.add(Arrays.toString(new double[]{box.minX, box.minY, box.maxX, box.maxY}));
        }
        Collections.sort(boxes);
        String key = boxes.toString();
        Integer id = FACE_KEYS.get(key);
        if (id == null) {
            id = FACES.size();
            if (id >= 4096) throw new IllegalStateException("Too many unique faces");
            FACE_KEYS.put(key, id);
            FACES.add(normalized);
        }
        cache.put(original, id);
        return id;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        Path output = Path.of(args[0]);
        Files.createDirectories(output);
        faceId(Shapes.empty(), Direction.Axis.X);
        int count = Block.BLOCK_STATE_REGISTRY.size();
        byte[] light = new byte[count], heights = new byte[count];
        int[] faces = new int[count * 6];
        List<Map<String, Object>> fixtures = new ArrayList<>();
        Set<String> selected = Set.of("air", "stone", "water", "lava", "oak_leaves", "glass",
            "stone_slab", "oak_stairs", "torch", "redstone_torch", "redstone_lamp", "candle",
            "sea_pickle", "light", "cave_vines", "respawn_anchor", "snow", "snow_block",
            "mangrove_roots", "powder_snow", "glowstone", "tinted_glass", "sculk_vein");
        Heightmap.Types[] types = {Heightmap.Types.WORLD_SURFACE,
            Heightmap.Types.MOTION_BLOCKING, Heightmap.Types.MOTION_BLOCKING_NO_LEAVES};
        for (int id = 0; id < count; id++) {
            BlockState state = Block.BLOCK_STATE_REGISTRY.byId(id);
            if (Block.BLOCK_STATE_REGISTRY.getId(state) != id) throw new IllegalStateException("State ID drift");
            int dampening = state.getLightDampening(), emission = state.getLightEmission();
            if (dampening < 0 || dampening > 15 || emission < 0 || emission > 15)
                throw new IllegalStateException("Invalid light properties: " + state);
            light[id] = (byte)(dampening | emission << 4);
            for (int i = 0; i < types.length; i++)
                if (types[i].isOpaque().test(state)) heights[id] |= 1 << i;
            for (Direction direction : Direction.values()) {
                faces[id * 6 + direction.ordinal()] = faceId(
                    LightEngine.getOcclusionShape(state, direction), direction.getAxis());
            }
            String name = BuiltInRegistries.BLOCK.getKey(state.getBlock()).getPath();
            if (selected.contains(name)) {
                Map<String, Object> row = new LinkedHashMap<>();
                row.put("id", id); row.put("state", state.toString());
                row.put("dampening", dampening); row.put("emission", emission);
                row.put("height_flags", heights[id]);
                row.put("faces", Arrays.copyOfRange(faces, id * 6, id * 6 + 6));
                fixtures.add(row);
            }
        }
        int faceCount = FACES.size();
        byte[] occlusion = new byte[(faceCount * faceCount + 7) / 8];
        for (int a = 0; a < faceCount; a++) for (int b = 0; b < faceCount; b++) {
            if (Shapes.faceShapeOccludes(FACES.get(a), FACES.get(b))) {
                int index = a * faceCount + b;
                occlusion[index >>> 3] |= 1 << (index & 7);
            }
        }
        // Check normalization against the native 3-D shape operation, rather
        // than assuming that a collision box or projected face is equivalent.
        long verifiedEdges = 0;
        for (int source = 0; source < count; source++) {
            for (int target : new int[]{source, (source * 31 + 17) % count, (source * 137 + 89) % count}) {
                for (Direction direction : Direction.values()) {
                    int a = faces[source * 6 + direction.ordinal()];
                    int b = faces[target * 6 + direction.getOpposite().ordinal()];
                    int index = a * faceCount + b;
                    boolean packed = (occlusion[index >>> 3] & 1 << (index & 7)) != 0;
                    boolean nativeValue = LightEngine.getLightBlockInto(Block.BLOCK_STATE_REGISTRY.byId(source),
                        Block.BLOCK_STATE_REGISTRY.byId(target), direction, 0) == 16;
                    if (packed != nativeValue)
                        throw new IllegalStateException("Face mismatch: " + source + "/" + target + "/" + direction);
                    verifiedEdges++;
                }
            }
        }
        Files.write(output.resolve("light_states.bin"), light);
        Files.write(output.resolve("height_flags.bin"), heights);
        Files.write(output.resolve("face_occlusion.bin"), occlusion);
        try (var stream = new DataOutputStream(Files.newOutputStream(output.resolve("state_faces_be.bin")))) {
            for (int face : faces) stream.writeShort(face);
        }
        List<Map<String, Object>> heightTypes = new ArrayList<>();
        for (Heightmap.Types type : types) {
            var buffer = Unpooled.buffer();
            try {
                Heightmap.Types.STREAM_CODEC.encode(buffer, type);
                if (buffer.readableBytes() != 1) throw new IllegalStateException("Unexpected heightmap ID codec");
                heightTypes.add(Map.of("name", type.getSerializationKey(), "wire_id", buffer.readUnsignedByte()));
            } finally { buffer.release(); }
        }
        Map<String, Object> metadata = new LinkedHashMap<>();
        metadata.put("minecraft", "26.1"); metadata.put("states", count);
        metadata.put("face_count", faceCount); metadata.put("verified_edges", verifiedEdges);
        metadata.put("directions", Arrays.stream(Direction.values()).map(Enum::name).toList());
        metadata.put("heightmap_types", heightTypes); metadata.put("fixtures", fixtures);
        Files.writeString(output.resolve("native-light.json"),
            new GsonBuilder().setPrettyPrinting().create().toJson(metadata));
        System.out.println("Exported " + count + " states, " + faceCount + " faces; " + verifiedEdges + " native edge checks");
    }
}
