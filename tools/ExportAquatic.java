/* Verify every generated submerged material against Java Edition 26.1. */
import com.google.gson.Gson;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.TreeMap;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.KelpBlock;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

public final class ExportAquatic {
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        var samples = new TreeMap<String, List<Object>>();
        for (int id = 0; id < Block.BLOCK_STATE_REGISTRY.size(); id++) {
            var state = Block.BLOCK_STATE_REGISTRY.byId(id);
            String name = BuiltInRegistries.BLOCK.getKey(state.getBlock()).getPath();
            if (name.equals("kelp")) {
                int age = state.getValue(KelpBlock.AGE);
                if (age < 20 || age > 23) continue;
                name += "_" + age;
            } else if (name.equals("tall_seagrass")) {
                name += "_" + state.getValue(BlockStateProperties.DOUBLE_BLOCK_HALF).getSerializedName();
            } else if (name.equals("sea_pickle")) {
                if (!state.getValue(BlockStateProperties.WATERLOGGED)) continue;
                name += "_" + state.getValue(BlockStateProperties.PICKLES);
            } else if (name.endsWith("_coral") || name.endsWith("_coral_fan")) {
                if (name.startsWith("dead_") || !state.getValue(BlockStateProperties.WATERLOGGED)) continue;
            } else if (!(name.endsWith("_coral_block") && !name.startsWith("dead_"))
                       && !name.equals("seagrass") && !name.equals("kelp_plant")) {
                continue;
            }
            var fluid = state.getFluidState();
            samples.put(name, List.of(id, !fluid.isEmpty(), fluid.isSource(), state.getLightEmission()));
        }
        Files.writeString(Path.of(args[0]).resolve("native-aquatic.json"), new Gson().toJson(samples));
    }
}
