import net.minecraft.SharedConstants;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.animal.cow.Cow;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.storage.loot.LootContext;
import net.minecraft.world.level.storage.loot.providers.number.UniformGenerator;
import net.minecraft.world.level.levelgen.LegacyRandomSource;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.registries.Registries;
import net.minecraft.data.registries.VanillaRegistries;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.enchantment.Enchantments;
import net.minecraft.world.level.storage.loot.LootParams;
import net.minecraft.world.level.storage.loot.parameters.LootContextParams;
import net.minecraft.world.level.storage.loot.functions.EnchantedCountIncreaseFunction;
import net.minecraft.util.context.ContextMap;
import net.minecraft.util.context.ContextKeySet;
import sun.misc.Unsafe;

public class ExportAnimalLootMath {
    static final class FixedRandom extends LegacyRandomSource {
        int integer, fraction;
        FixedRandom() { super(1L); }
        @Override public int nextInt(int bound) {
            if(integer<0 || integer>=bound)throw new AssertionError(bound);
            return integer;
        }
        @Override public float nextFloat() { return fraction/(float)(1<<24); }
    }
    static final class ProbeCow extends Cow {
        boolean infant;
        ItemStack held;
        ProbeCow() { super(EntityType.COW,null); }
        @Override public boolean isBaby() { return infant; }
        int baseXp() { return getBaseExperienceReward(null); }
        boolean babyLoot() { return shouldDropLoot(null); }
        @Override public ItemStack getItemBySlot(EquipmentSlot slot) {
            return slot==EquipmentSlot.MAINHAND?held:ItemStack.EMPTY;
        }
    }
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();Bootstrap.bootStrap();
        var jar=java.nio.file.Path.of(EntityType.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        var hash=java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(java.nio.file.Files.readAllBytes(jar)));
        if(!hash.equals("bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840"))throw new AssertionError(hash);
        System.out.println("jar "+hash);
        var lookup=VanillaRegistries.createLookup();
        for(var pending:BuiltInRegistries.DATA_COMPONENT_INITIALIZERS.build(lookup))pending.apply();
        var field=Unsafe.class.getDeclaredField("theUnsafe");field.setAccessible(true);
        Unsafe unsafe=(Unsafe)field.get(null);
        FixedRandom random=new FixedRandom();
        ProbeCow cow=(ProbeCow)unsafe.allocateInstance(ProbeCow.class);
        unsafe.putObject(cow,unsafe.objectFieldOffset(Entity.class.getDeclaredField("random")),random);
        for(int value=0;value<3;value++) {
            random.integer=value;
            System.out.println("xp "+value+" "+cow.baseXp());
        }
        cow.infant=true;
        System.out.println("baby "+cow.babyLoot()+" "+cow.shouldDropExperience());
        LootContext context=(LootContext)unsafe.allocateInstance(LootContext.class);
        unsafe.putObject(context,unsafe.objectFieldOffset(LootContext.class.getDeclaredField("random")),random);
        var keys=new ContextKeySet.Builder().required(LootContextParams.ATTACKING_ENTITY).build();
        var parameters=new ContextMap.Builder().withParameter(LootContextParams.ATTACKING_ENTITY,cow).create(keys);
        var params=new LootParams(null,parameters,java.util.Map.of(),0f);
        unsafe.putObject(context,unsafe.objectFieldOffset(LootContext.class.getDeclaredField("params")),params);
        var looting=lookup.lookupOrThrow(Registries.ENCHANTMENT).getOrThrow(Enchantments.LOOTING);
        var increase=EnchantedCountIncreaseFunction.lootingMultiplier(lookup,UniformGenerator.between(0,1)).build();
        for(int[] range:new int[][]{{0,2},{1,3},{1,2}}) {
            for(int value=0;value<=range[1]-range[0];value++) {
                random.integer=value;
                System.out.println("count "+range[0]+" "+range[1]+" "+value+" "+UniformGenerator.between(range[0],range[1]).getInt(context));
            }
        }
        for(int level:new int[]{0,1,2,3,255})for(int fraction:new int[]{0,1,4194304,8388607,8388608,16777215})for(int before:new int[]{0,1}) {
            random.fraction=fraction;
            cow.held=new ItemStack(Items.DIAMOND_SWORD);
            if(level>0)cow.held.enchant(looting,level);
            ItemStack stack=new ItemStack(Items.LEATHER,before);
            stack=increase.apply(stack,context);
            System.out.println("increase "+level+" "+fraction+" "+before+" "+stack.getCount()+" "+BuiltInRegistries.ITEM.getKey(stack.getItem()));
        }
    }
}
