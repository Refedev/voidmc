/* Development-only static block predicate export; no world/server/GUI. */
import java.nio.file.*;
import java.util.*;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonParser;
import com.mojang.serialization.Codec;
import com.mojang.serialization.JsonOps;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.NaturalSpawner;
import net.minecraft.world.level.block.Block;
import net.minecraft.util.KeyframeTrack;
import net.minecraft.world.attribute.LerpFunction;

public final class ExportSpawningData {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion(); Bootstrap.bootStrap();
        Path output=Path.of(args[0]);
        int count=Block.BLOCK_STATE_REGISTRY.size();byte[] flags=new byte[count];
        var blocks=new LinkedHashMap<String,List<Integer>>();
        for (int id=0;id<count;id++) {
            var state=Block.BLOCK_STATE_REGISTRY.byId(id);
            boolean floor=state.isValidSpawn(EmptyBlockGetter.INSTANCE,BlockPos.ZERO,EntityType.ZOMBIE);
            boolean empty=NaturalSpawner.isValidEmptySpawnBlock(EmptyBlockGetter.INSTANCE,BlockPos.ZERO,
                state,state.getFluidState(),EntityType.ZOMBIE);
            flags[id]=(byte)((floor?1:0)|(empty?2:0));
            String name=BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
            var range=blocks.get(name);
            if(range==null){range=new ArrayList<>(List.of(id,id));blocks.put(name,range);}
            range.set(1,id);
        }
        Files.write(output.resolve("spawn_flags_raw.bin"),flags);
        var timeline=JsonParser.parseReader(new java.io.InputStreamReader(
            ExportSpawningData.class.getClassLoader().getResourceAsStream("data/minecraft/timeline/day.json"),
            java.nio.charset.StandardCharsets.UTF_8)).getAsJsonObject();
        int period=timeline.get("period_ticks").getAsInt();
        var track=KeyframeTrack.mapCodec(Codec.FLOAT).codec().parse(JsonOps.INSTANCE,
            timeline.getAsJsonObject("tracks").get("minecraft:gameplay/sky_light_level")).getOrThrow();
        var sampler=track.bakeSampler(Optional.of(period),LerpFunction.ofFloat());
        byte[] darken=new byte[period];
        for(int tick=0;tick<period;tick++)darken[tick]=(byte)Math.clamp((int)(15.0f-sampler.sample(tick)*15.0f),0,15);
        Files.write(output.resolve("sky_darken.bin"),darken);
        var fixtures=new ArrayList<List<Number>>();
        for(long tick:new long[]{-1,0,133,6000,11867,12000,13000,13670,18000,22330,23999,24000,24001})
            fixtures.add(List.of(tick,(int)(15.0f-sampler.sample(tick)*15.0f)));
        Files.writeString(output.resolve("native-spawning.json"),new GsonBuilder().setPrettyPrinting().create()
            .toJson(Map.of("states",count,"blocks",blocks,"sky_fixtures",fixtures)));
    }
}
