"""Independent standalone Java numeric reference; never execute Minecraft."""
import hashlib,json,subprocess,tempfile
from pathlib import Path

JAVA='''import java.nio.file.*;
public class ExperienceArithmeticReference {
  static int needed(int level) {
    if(level>=30)return 112+(level-30)*9;
    if(level>=15)return 37+(level-15)*5;
    return 7+level*2;
  }
  public static void main(String[] args)throws Exception {
    for(String line:Files.readAllLines(Path.of(args[0]))) {
      String[] p=line.split(" ");
      float progress=Float.intBitsToFloat((int)Long.parseLong(p[0],16));
      int level=Integer.parseInt(p[1]),total=Integer.parseInt(p[2]),points=Integer.parseInt(p[3]);
      progress+=(float)points/(float)needed(level);
      total=Math.max(0,Math.min(Integer.MAX_VALUE,total+points));
      while(progress>=1.0F) {
        progress=(progress-1.0F)*(float)needed(level);
        level++;
        progress/=(float)needed(level);
      }
      System.out.println(Integer.toHexString(Float.floatToRawIntBits(progress))+" "+level+" "+total);
    }
  }
}
'''

def main():
    root=Path(__file__).resolve().parents[1];reference=root.parent/'reference-26.1'
    inputs=[('00000000',0,0,n) for n in (0,1,6,7,8,16,17,315,352,1395,1507,2477,1000000,2147483647)]
    inputs += [('3f000000',level,total,points) for level,total,points in ((14,280,20),(15,315,37),(29,1288,107),(30,1395,112),(80,10000,2477))]
    inputs += [('3f7fffff',0,0,1),('3f800000',0,0,0),('00000000',0,2147483646,3)]
    # This uses only our standalone arithmetic transcription and the JDK. The
    # classpath never contains Minecraft; this is not a running-game oracle.
    with tempfile.TemporaryDirectory(prefix='xp-numeric-reference-') as directory:
        temp=Path(directory);source=temp/'ExperienceArithmeticReference.java';source.write_text(JAVA,encoding='utf-8')
        data=temp/'cases.txt';data.write_text('\n'.join(' '.join(map(str,row)) for row in inputs),encoding='utf-8')
        result=subprocess.run(['C:/Program Files/Java/jdk-26.0.1/bin/java.exe',str(source),str(data)],capture_output=True,text=True,encoding='utf-8')
        if result.returncode:raise RuntimeError(result.stderr)
    rows=[]
    for before,line in zip(inputs,result.stdout.splitlines()):
        bits,level,total=line.split();rows.append({'input_progress_bits':before[0],'input_level':before[1],
            'input_total':before[2],'points':before[3],'progress_bits':bits.zfill(8),'level':int(level),'total':int(total)})
    if len(rows)!=len(inputs):raise RuntimeError('missing Java arithmetic rows')
    entities_raw=(reference/'entities.json').read_bytes()
    entity=next(row for row in json.loads(entities_raw) if row['name']=='experience_orb')
    fixture={'version':'26.1','protocol':775,'entity_type':entity['id'],'value_metadata_key':entity['metadataKeys'].index('value'),
        'value_metadata_type':1,'normal_orb_values':[1,3,7,17,37,73,149,307,617,1237,2477],
        'balance_cases':rows,'java_reference_source':JAVA,'java_reference_sha256':hashlib.sha256(JAVA.encode()).hexdigest(),
        'method':'standalone Java float arithmetic transcribed from exact target static bytecode, not executing Minecraft',
        'entities_sha256':hashlib.sha256(entities_raw).hexdigest(),
        'native':json.loads((reference/'xp-reference/sources.json').read_bytes())}
    (root/'tests/data/experience_reference.json').write_text(json.dumps(fixture,indent=2)+'\n',encoding='utf-8')
    print(f'{len(rows)} independent Java float32 cases; Minecraft not executed')

if __name__=='__main__':main()
