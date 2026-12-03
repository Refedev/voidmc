/* Java 26.1 sign support flags, canonical items and front geometry. */
import com.google.gson.Gson;
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.tags.BlockTags;
import net.minecraft.world.item.DyeColor;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.BlockEntityType;
import net.minecraft.world.level.block.state.BlockState;

public final class ExportSignPlacement {
    private static final BlockPos POS = new BlockPos(0, 64, 0);
    private static final Direction[] SIDES = {
        Direction.NORTH, Direction.SOUTH, Direction.WEST, Direction.EAST
    };

    private static final class World extends ServerLevel {
        Map<BlockPos, BlockState> states;
        World() { super(null, null, null, null, null, null, false, 0L, List.of(), false); }
        @Override public BlockState getBlockState(BlockPos pos) {
            return states.getOrDefault(pos, Blocks.AIR.defaultBlockState());
        }
    }

    private static World sampleWorld() throws Exception {
        Field field = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        field.setAccessible(true);
        var world = (World) ((sun.misc.Unsafe) field.get(null)).allocateInstance(World.class);
        world.states = new HashMap<>();
        return world;
    }

    private static int support(BlockState state) {
        var empty = EmptyBlockGetter.INSTANCE;
        int flags = state.isSolid() ? 1 : 0;
        if (state.isFaceSturdy(empty, POS, Direction.DOWN, SupportType.CENTER)) flags |= 2;
        if (Block.isFaceFull(state.getCollisionShape(empty, POS), Direction.DOWN)) flags |= 4;
        for (int index = 0; index < SIDES.length; index++) {
            if (state.isFaceSturdy(empty, POS, SIDES[index], SupportType.FULL)) flags |= 8 << index;
        }
        return flags;
    }

    private static void bindWallHangingSignTag() throws Exception {
        var tag = BlockTags.WALL_HANGING_SIGNS;
        var path = "data/minecraft/tags/block/" + tag.location().getPath() + ".json";
        var bind = Holder.Reference.class.getDeclaredMethod("bindTags", Collection.class);
        bind.setAccessible(true);
        try (var reader = new InputStreamReader(Objects.requireNonNull(
                ExportSignPlacement.class.getClassLoader().getResourceAsStream(path)), StandardCharsets.UTF_8)) {
            for (var entry : JsonParser.parseReader(reader).getAsJsonObject().getAsJsonArray("values")) {
                var block = BuiltInRegistries.BLOCK.getValue(Identifier.parse(entry.getAsString()));
                bind.invoke(BuiltInRegistries.BLOCK.wrapAsHolder(block), List.of(tag));
            }
        }
        if (!Blocks.OAK_WALL_HANGING_SIGN.defaultBlockState().is(tag)) throw new AssertionError("hanging sign tag");
    }

    private static List<Object> supportSamples(World world) {
        var standing = Blocks.OAK_SIGN.defaultBlockState();
        var ceiling = Blocks.OAK_HANGING_SIGN.defaultBlockState();
        var wall = Blocks.OAK_WALL_SIGN.defaultBlockState().setValue(WallSignBlock.FACING, Direction.NORTH);
        var hanging = Blocks.OAK_WALL_HANGING_SIGN.defaultBlockState()
            .setValue(WallHangingSignBlock.FACING, Direction.NORTH);
        var wallHanging = (WallHangingSignBlock) hanging.getBlock();
        var rows = new ArrayList<Object>();
        for (var base : List.of(Blocks.AIR, Blocks.STONE, Blocks.GLASS, Blocks.OAK_FENCE, Blocks.TORCH,
                Blocks.OAK_SLAB, Blocks.OAK_STAIRS, Blocks.IRON_CHAIN, Blocks.OAK_HANGING_SIGN,
                Blocks.OAK_WALL_HANGING_SIGN)) {
            for (var state : base.getStateDefinition().getPossibleStates()) {
                for (var dir : Direction.values()) world.states.put(POS.relative(dir), state);
                rows.add(List.of(Block.getId(state), standing.canSurvive(world, POS), wall.canSurvive(world, POS),
                    ceiling.canSurvive(world, POS), hanging.canSurvive(world, POS), wallHanging.canPlace(hanging, world, POS)));
            }
        }
        return rows;
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        bindWallHangingSignTag();
        var path = Path.of(args[0]);
        byte[] flags = new byte[Block.BLOCK_STATE_REGISTRY.size()];
        for (int state = 0; state < flags.length; state++) flags[state] = (byte) support(Block.stateById(state));
        Files.write(path.resolve("native-sign-support.bin"), flags);

        var blocks = new ArrayList<Object>();
        var geometry = new ArrayList<Object>();
        for (var block : BuiltInRegistries.BLOCK) {
            if (!(block instanceof SignBlock sign)) continue;
            var states = block.getStateDefinition().getPossibleStates();
            var name = BuiltInRegistries.BLOCK.getKey(block).getPath();
            var item = block.asItem();
            blocks.add(List.of(name, Block.getId(states.getFirst()), Block.getId(states.getLast()),
                BuiltInRegistries.ITEM.getId(item)));
            if (!name.startsWith("oak_")) continue;
            for (var state : states) {
                var center = sign.getSignHitboxCenterPosition(state);
                geometry.add(List.of(Block.getId(state), center.x, center.z, sign.getYRotationDegrees(state)));
            }
        }
        var applicators = new LinkedHashMap<String, Object>();
        for (var color : DyeColor.values()) {
            String name = color.getSerializedName();
            var item = BuiltInRegistries.ITEM.getValue(net.minecraft.resources.Identifier.withDefaultNamespace(name + "_dye"));
            applicators.put(name, BuiltInRegistries.ITEM.getId(item));
        }
        for (var item : List.of(Items.HONEYCOMB, Items.INK_SAC, Items.GLOW_INK_SAC)) {
            applicators.put(BuiltInRegistries.ITEM.getKey(item).getPath(), BuiltInRegistries.ITEM.getId(item));
        }
        var sounds = new LinkedHashMap<String, String>();
        for (var entry : Map.of("dye", SoundEvents.DYE_USE, "glow", SoundEvents.GLOW_INK_SAC_USE,
                "ink", SoundEvents.INK_SAC_USE, "failed", SoundEvents.WAXED_SIGN_INTERACT_FAIL,
                "hanging_failed", SoundEvents.WAXED_HANGING_SIGN_INTERACT_FAIL).entrySet()) {
            sounds.put(entry.getKey(), entry.getValue().location().toString());
        }
        var data = new LinkedHashMap<String, Object>();
        data.put("variants", blocks);
        data.put("geometry", geometry);
        data.put("support", supportSamples(sampleWorld()));
        data.put("applicators", applicators);
        data.put("sounds", new TreeMap<>(sounds));
        data.put("types", new TreeMap<>(Map.of("sign", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.SIGN),
            "hanging_sign", BuiltInRegistries.BLOCK_ENTITY_TYPE.getId(BlockEntityType.HANGING_SIGN))));
        data.put("wax_event", LevelEvent.PARTICLES_AND_SOUND_WAX_ON);
        Files.writeString(path.resolve("native-sign-placement.json"), new Gson().toJson(data));
    }
}
