const {spawnSync}=require('node:child_process');
const {mkdtempSync,rmSync}=require('node:fs');
const {join,resolve}=require('node:path');
const {tmpdir}=require('node:os');
const root=resolve(__dirname,'..');
const out=mkdtempSync(join(tmpdir(),'yadok-vad-'));
function run(args){const r=spawnSync(process.execPath,args,{cwd:root,stdio:'inherit'});if(r.error)throw r.error;if(r.status!==0)throw new Error(`Command failed (${r.status})`);}
try {
  run([join(root,'node_modules/typescript/bin/tsc'),'lib/voice/voice-vad.ts','lib/voice/voice-capture.ts','--target','ES2020','--module','commonjs','--strict','--lib','ES2020,DOM','--skipLibCheck','--outDir',out]);
  run([join(root,'tests/voice-vad.test.cjs'),join(out,'voice-vad.js')]);
} catch(err){console.error(err.message);process.exitCode=1;} finally{rmSync(out,{recursive:true,force:true});}
