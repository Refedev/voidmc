/* Read Java 26.1 bed geometry, standing positions and wire fixtures. */
import com.google.gson.Gson;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import java.lang.reflect.Field;
import java.nio.file.*;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.*;
import net.minecraft.core.registries.*;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.chat.Component;
import net.minecraft.network.protocol.game.*;
import net.minecraft.network.syncher.*;
import net.minecraft.resources.Identifier;
import net.minecraft.server.Bootstrap;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.players.SleepStatus;
import net.minecraft.tags.*;
import net.minecraft.world.entity.*;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.border.WorldBorder;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.phys.*;
import net.minecraft.world.phys.shapes.*;

public final class ExportSleep {
    private static final BlockPos HEAD=new BlockPos(-1,64,16);

    private static Field field(Class<?> owner,String name) throws Exception {
        var field=owner.getDeclaredField(name);field.setAccessible(true);return field;
    }

    private static class Room extends ServerLevel {
        Map<BlockPos,BlockState> cells;
        WorldBorder border;
        Room() { super(null,null,null,null,null,null,false,0L,List.of(),false); }
        @Override public BlockState getBlockState(BlockPos p) {
            return cells.getOrDefault(p,Blocks.AIR.defaultBlockState());
        }
        @Override public WorldBorder getWorldBorder() { return border; }
        @Override public Iterable<VoxelShape> getBlockCollisions(Entity entity,AABB box) {
            var collisions=new ArrayList<VoxelShape>();
            for(var entry:cells.entrySet()) {
                var p=entry.getKey();
                var shape=entry.getValue().getCollisionShape(this,p).move(p.getX(),p.getY(),p.getZ());
                if(Shapes.joinIsNotEmpty(Shapes.create(box),shape,BooleanOp.AND)) collisions.add(shape);
            }
            return collisions;
        }
    }

    private static String packet(java.util.function.Consumer<RegistryFriendlyByteBuf> encode) {
        var buffer=new RegistryFriendlyByteBuf(Unpooled.buffer(),RegistryAccess.EMPTY);
        try { encode.accept(buffer);return ByteBufUtil.hexDump(buffer); } finally { buffer.release(); }
    }

    private static void blockFlags(Path directory) throws Exception {
        var tags=Map.of("fire",BlockTags.FIRE,"climbable",BlockTags.CLIMBABLE,
                        "invalid_spawn_inside",BlockTags.INVALID_SPAWN_INSIDE);
        var memberships=new HashMap<Block,List<TagKey<Block>>>();
        for(var line:Files.readAllLines(directory.resolve("bed-tags.txt"))) {
            var row=line.split(" ");
            memberships.computeIfAbsent(BuiltInRegistries.BLOCK.getValue(Identifier.withDefaultNamespace(row[1])),
                                        ignored->new ArrayList<>()).add(tags.get(row[0]));
        }
        for(var block:BuiltInRegistries.BLOCK) {
            var holder=BuiltInRegistries.BLOCK.wrapAsHolder(block);
            var method=holder.getClass().getDeclaredMethod("bindTags",Collection.class);
            method.setAccessible(true);method.invoke(holder,memberships.getOrDefault(block,List.of()));
        }
        int count=Block.BLOCK_STATE_REGISTRY.size();
        var packed=new byte[(count+1)/2];
        for(int id=0;id<count;id++) {
            var state=Block.stateById(id);
            int bits=(state.isSuffocating(EmptyBlockGetter.INSTANCE,HEAD)?1:0)
                |(EntityType.PLAYER.isBlockDangerous(state)?2:0)|(state.is(BlockTags.INVALID_SPAWN_INSIDE)?4:0)
                |(state.is(BlockTags.CLIMBABLE)?8:0);
            packed[id/2]|=(byte)(bits<<(4*(id%2)));
        }
        Files.write(directory.resolve("bed-flags.bin"),packed);
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var out=Path.of(args[0]);blockFlags(out);
        var data=new LinkedHashMap<String,Object>();
        var unsafe=(sun.misc.Unsafe)field(sun.misc.Unsafe.class,"theUnsafe").get(null);
        var room=(Room)unsafe.allocateInstance(Room.class);room.cells=new HashMap<>();room.border=new WorldBorder();
        var actor=(Entity)unsafe.allocateInstance(net.minecraft.world.entity.decoration.ArmorStand.class);
        actor.setId(301);
        var pose=(EntityDataAccessor<Pose>)field(Entity.class,"DATA_POSE").get(null);
        var location=(EntityDataAccessor<Optional<BlockPos>>)field(LivingEntity.class,"SLEEPING_POS_ID").get(null);
        data.put("pose",List.of(pose.id(),EntityDataSerializers.getSerializedId(pose.serializer()),Pose.SLEEPING.ordinal(),Pose.STANDING.ordinal()));
        data.put("location",List.of(location.id(),EntityDataSerializers.getSerializedId(location.serializer())));
        data.put("sleeping",packet(b->ClientboundSetEntityDataPacket.STREAM_CODEC.encode(b,new ClientboundSetEntityDataPacket(301,
            List.of(SynchedEntityData.DataValue.create(pose,Pose.SLEEPING),SynchedEntityData.DataValue.create(location,Optional.of(HEAD)))))));
        data.put("standing",packet(b->ClientboundSetEntityDataPacket.STREAM_CODEC.encode(b,new ClientboundSetEntityDataPacket(301,
            List.of(SynchedEntityData.DataValue.create(pose,Pose.STANDING),SynchedEntityData.DataValue.create(location,Optional.empty()))))));
        data.put("wake",ClientboundAnimatePacket.WAKE_UP);
        data.put("wake_hex",packet(b->ClientboundAnimatePacket.STREAM_CODEC.encode(b,new ClientboundAnimatePacket(actor,ClientboundAnimatePacket.WAKE_UP))));
        data.put("missing_hex",packet(b->ClientboundGameEventPacket.STREAM_CODEC.encode(b,new ClientboundGameEventPacket(ClientboundGameEventPacket.NO_RESPAWN_BLOCK_AVAILABLE,0))));
        data.put("bar_hex",packet(b->ClientboundSetActionBarTextPacket.STREAM_CODEC.encode(b,new ClientboundSetActionBarTextPacket(Component.translatable("block.minecraft.bed.no_sleep")))));
        data.put("action",ServerboundPlayerCommandPacket.Action.STOP_SLEEPING.ordinal());
        data.put("duration",Player.SLEEP_DURATION);
        data.put("dimensions",List.of(EntityType.PLAYER.getWidth(),EntityType.PLAYER.getHeight()));

        var monsters=new ArrayList<String>();
        for(var pair:Map.ofEntries(Map.entry("zombie","zombie.Zombie"),Map.entry("husk","zombie.Husk"),
            Map.entry("drowned","zombie.Drowned"),Map.entry("skeleton","skeleton.Skeleton"),
            Map.entry("stray","skeleton.Stray"),Map.entry("bogged","skeleton.Bogged"),
            Map.entry("creeper","Creeper"),Map.entry("spider","spider.Spider"),Map.entry("cave_spider","spider.CaveSpider"),
            Map.entry("witch","Witch"),Map.entry("evoker","illager.Evoker")).entrySet()) {
            var type=Class.forName("net.minecraft.world.entity.monster."+pair.getValue());
            if(Monster.class.isAssignableFrom(type)
                && type.getMethod("isPreventingPlayerRest",ServerLevel.class,Player.class).getDeclaringClass()==Monster.class)
                monsters.add(pair.getKey());
        }
        Collections.sort(monsters);data.put("monsters",monsters);

        var offsets=BedBlock.class.getDeclaredMethod("bedSurroundStandUpOffsets",Direction.class,Direction.class);
        var above=BedBlock.class.getDeclaredMethod("bedAboveStandUpOffsets",Direction.class);
        offsets.setAccessible(true);above.setAccessible(true);
        var order=new ArrayList<Object>();var cases=new ArrayList<Object>();
        var floor=Blocks.STONE.defaultBlockState();
        for(var facing:Direction.Plane.HORIZONTAL) {
            for(var side:List.of(facing.getClockWise(),facing.getCounterClockWise()))
                order.add(List.of(facing.getName(),side.getName(),offsets.invoke(null,facing,side),above.invoke(null,facing)));
            for(float yaw:new float[]{-180f,-90f,0f,90f}) for(int layout=0;layout<4;layout++) {
                room.cells.clear();var bed=Blocks.RED_BED.defaultBlockState().setValue(BedBlock.FACING,facing);
                var foot=HEAD.relative(facing.getOpposite());
                room.cells.put(HEAD,bed.setValue(BedBlock.PART,net.minecraft.world.level.block.state.properties.BedPart.HEAD));
                room.cells.put(foot,bed);
                if(layout<3) for(int x=-2;x<=2;x++) for(int z=-2;z<=2;z++) room.cells.put(HEAD.offset(x,-1,z),floor);
                if(layout==1) room.cells.put(HEAD.relative(facing.getClockWise()),floor);
                if(layout==2) for(var side:List.of(facing.getClockWise(),facing.getCounterClockWise()))
                    room.cells.put(HEAD.relative(side),floor);
                var position=BedBlock.findStandUpPosition(EntityType.PLAYER,room,HEAD,facing,yaw).orElse(null);
                cases.add(Arrays.asList(facing.getName(),yaw,layout,position==null?null:List.of(position.x,position.y,position.z)));
            }
        }
        data.put("offsets",order);data.put("stand_cases",cases);
        var anchorOffsets=(List<Vec3i>)field(RespawnAnchorBlock.class,"RESPAWN_OFFSETS").get(null);
        data.put("anchor_offsets",anchorOffsets.stream().map(v->List.of(v.getX(),v.getY(),v.getZ())).toList());
        var anchorCases=new ArrayList<Object>();
        var anchor=Blocks.RESPAWN_ANCHOR.defaultBlockState().setValue(RespawnAnchorBlock.CHARGE,1);
        // A single available ledge on each of the three rings, then special floors.
        for(int layout=0;layout<30;layout++) {
            room.cells.clear();
            room.cells.put(HEAD,anchor);
            if(layout<24) {
                var candidate=HEAD.offset(anchorOffsets.get(layout));
                room.cells.put(candidate.below(),floor);
            } else if(layout==25) {
                room.cells.put(HEAD.above(2),floor);
            } else if(layout>=26) {
                var support=switch(layout) {
                    case 26 -> Blocks.MAGMA_BLOCK;
                    case 27 -> Blocks.STONE_SLAB;
                    case 28 -> Blocks.SOUL_SAND;
                    default -> Blocks.STONE;
                };
                room.cells.put(HEAD.north().below(),support.defaultBlockState());
                room.cells.put(HEAD.west().below(),floor);
                if(layout==29) room.cells.put(HEAD.north().above(),floor);
            }
            var found=RespawnAnchorBlock.findStandUpPosition(EntityType.PLAYER,room,HEAD).orElse(null);
            var cells=new ArrayList<Object>();
            for(var p:room.cells.keySet().stream().sorted().toList())
                cells.add(List.of(p.getX(),p.getY(),p.getZ(),Block.getId(room.cells.get(p))));
            anchorCases.add(Arrays.asList(cells,found==null?null:List.of(found.x,found.y,found.z)));
        }
        data.put("anchor_cases",anchorCases);
        var sleeps=new SleepStatus();var active=field(SleepStatus.class,"activePlayers");var quorum=new ArrayList<Object>();
        for(int players:new int[]{0,1,2,7,19,100}) for(int percent:new int[]{0,1,25,50,100,101}) {
            active.setInt(sleeps,players);quorum.add(List.of(players,percent,sleeps.sleepersNeeded(percent)));
        }
        data.put("quorum",quorum);
        Files.writeString(out.resolve("native-sleep.json"),new Gson().toJson(data));
    }
}
