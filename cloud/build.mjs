import { readFile,writeFile,mkdir,copyFile,readdir } from 'node:fs/promises';
const publicAssets={};
for(const name of await readdir('public')) {
  const type={html:'text/html',css:'text/css',js:'application/javascript',svg:'image/svg+xml',json:'application/json'}[name.split('.').pop()];
  if(type) publicAssets[name]={type:type+'; charset=utf-8',data:await readFile('public/'+name,'utf8')};
}
const modules=['shared.mjs','devices.mjs','events.mjs','publishing.mjs','service.mjs'];
const parts=await Promise.all(modules.map(async file=>(await readFile(file,'utf8')).replace(/^import [^\n]+ from '\.\/[^']+';\s*$/gm,'').replace(/^export \{[^}]+\};\s*$/gm,'')));
const source=parts.join('\n');
const server=source+'\nconst staticFiles='+JSON.stringify(publicAssets)+';\n'+`
export default {async fetch(req,env,ctx) {
  try {
    const path=new URL(req.url).pathname;
    if(path.startsWith('/api/')) return await route(req,env,ctx);
    const file=staticFiles[path==='/'?'index.html':path.slice(1)];
    if(!file || !file.type || !['GET','HEAD'].includes(req.method))return new Response('Страница не найдена',{status:404});
    const page=path==='/' && /^[a-zA-Z0-9_]{5,32}$/.test(env.BOT_USERNAME||'')?file.data.replace('https://t.me/streamcutttbot','https://t.me/'+env.BOT_USERNAME):file.data;
    return new Response(req.method==='HEAD'?null:page,{headers:{'Content-Type':file.type,'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'}});
  }catch(error){return failure(error);}
}};
`;
await mkdir('dist/server',{recursive:true});await mkdir('dist/.openai',{recursive:true});
await writeFile('dist/server/index.js',server);
try {
  await copyFile('.openai/hosting.json', 'dist/.openai/hosting.json');
} catch (error) {
  if (error.code !== 'ENOENT') throw error;
  await copyFile('hosting.example.json', 'dist/.openai/hosting.json');
}
await import('data:text/javascript;base64,'+Buffer.from(server).toString('base64'));
