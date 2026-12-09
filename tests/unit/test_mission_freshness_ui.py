"""Execute Mission Control's UI against changing observer responses."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const [viewPath,missionPath,indexPath,scenario]=process.argv.slice(1);
const escape=value=>String(value).replace(/[&<>"']/g,c=>({
 '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
}[c]));
const decode=value=>value.replace(/&(amp|lt|gt|quot|#39|nbsp);/g,(_,key)=>({
 amp:'&',lt:'<',gt:'>',quot:'"','#39':"'",nbsp:'\u00a0'
}[key]));
const voidTags=new Set(['area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr']);

// This inert DOM models the nodes and selector presence used by mission.js and
// its real renderer. Missing tables/summaries return null, never fabricated nodes.
class TextNode {
 constructor(value){this.value=value;this.parentElement=null;this.nodeType=3;}
 get textContent(){return this.value;}
 get outerHTML(){return escape(this.value);}
}
class Element {
 constructor(name,attributes={}){
  this.localName=name;this.attributes=attributes;this.parentElement=null;
  this.childNodes=[];this.nodeType=1;this.handlers={};this.scrollLeft=0;this.scrollTop=0;
  if(name==='details')this.open=Object.hasOwn(attributes,'open');
  this.classList={toggle:(name,force)=>{
   const names=new Set(this.className.split(/\s+/).filter(Boolean));
   const enabled=force===undefined?!names.has(name):Boolean(force);
   enabled?names.add(name):names.delete(name);this.className=[...names].join(' ');
   return enabled;
  }};
 }
 get id(){return this.attributes.id||'';}
 get className(){return this.attributes.class||'';}
 set className(value){this.attributes.class=String(value);}
 get dataset(){return Object.fromEntries(Object.entries(this.attributes)
  .filter(([key])=>key.startsWith('data-'))
  .map(([key,value])=>[key.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase()),value]));}
 get children(){return this.childNodes.filter(node=>node.nodeType===1);}
 get isConnected(){let node=this;while(node.parentElement)node=node.parentElement;return node.localName==='#document';}
 append(...nodes){
  for(let node of nodes){
   if(typeof node==='string')node=new TextNode(node);
   if(node.parentElement)node.parentElement.childNodes=node.parentElement.childNodes.filter(item=>item!==node);
   node.parentElement=this;this.childNodes.push(node);
  }
 }
 replaceChildren(...nodes){for(const node of this.childNodes)node.parentElement=null;this.childNodes=[];this.append(...nodes);}
 get textContent(){return this.childNodes.map(node=>node.textContent).join('');}
 set textContent(value){this.replaceChildren(new TextNode(String(value)));}
 get innerHTML(){return this.childNodes.map(node=>node.outerHTML).join('');}
 set innerHTML(value){this.replaceChildren(...parseMarkup(String(value)).childNodes);}
 get outerHTML(){
  const attrs=Object.entries(this.attributes).map(([key,value])=>` ${key}="${escape(value)}"`).join('');
  return `<${this.localName}${attrs}>`+(voidTags.has(this.localName)?'':this.innerHTML+`</${this.localName}>`);
 }
 matches(selector){return selector.split(',').some(part=>{
  const value=part.trim();
  if(value.startsWith('#'))return this.id===value.slice(1);
  if(value.startsWith('.'))return this.className.split(/\s+/).includes(value.slice(1));
  const attr=value.match(/^\[([\w-]+)\]$/);
  if(attr)return Object.hasOwn(this.attributes,attr[1]);
  if(/^[\w-]+$/.test(value))return this.localName===value;
  throw Error('DOM fixture does not implement selector '+value);
 });}
 querySelectorAll(selector){
  if(selector.startsWith(':scope > '))return this.children.filter(node=>node.matches(selector.slice(9)));
  const found=[];
  for(const child of this.children){if(child.matches(selector))found.push(child);found.push(...child.querySelectorAll(selector));}
  return found;
 }
 querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
 closest(selector){return this.matches(selector)?this:this.parentElement?.closest(selector)||null;}
 addEventListener(name,fn){this.handlers[name]=fn;}
 scrollTo(left,top){this.scrollLeft=left;this.scrollTop=top;}
 getBoundingClientRect(){return {top:0};}
 focus(){document.activeElement=this;}
}
function parseMarkup(html){
 const root=new Element('fragment'),stack=[root];
 for(const token of html.match(/<!--[\s\S]*?-->|<![^>]*>|<\/?[^>]+>|[^<]+/g)||[]){
  if(token.startsWith('<!'))continue;
  const end=token.match(/^<\/([\w-]+)\s*>$/);
  if(end){assert.equal(stack.at(-1).localName,end[1]);stack.pop();continue;}
  const start=token.match(/^<([\w-]+)([^>]*)>$/s);
  if(start){
   const attributes={};
   for(const match of start[2].matchAll(/([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g))
    attributes[match[1]]=decode(match[2]??match[3]??match[4]??'');
   const node=new Element(start[1],attributes);stack.at(-1).append(node);
   if(!voidTags.has(node.localName)&&!token.endsWith('/>'))stack.push(node);
  }else stack.at(-1).append(new TextNode(decode(token)));
 }
 assert.equal(stack.length,1,'balanced fixture markup');
 return root;
}
const document=new Element('#document');
// Keep the actual page's panel/control structure; script/style text is not DOM UI.
document.innerHTML=fs.readFileSync(indexPath,'utf8')
 .replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1>/gi,'');
document.body=document.querySelector('body');
document.documentElement=document.querySelector('html');
Object.assign(document.documentElement,{clientWidth:1200,clientHeight:800});
Object.assign(document,{activeElement:null,hidden:false,elementFromPoint:()=>null});
const get=selector=>{
 const element=document.querySelector(selector);assert.ok(element,'actual index element '+selector);return element;
};
const holder=get('#externalSprintContent'),release=get('#releaseContent');
assert.equal(holder.querySelector('table'),null);
assert.equal(release.querySelector('.release-summary'),null);
assert.equal(document.querySelector('#does-not-exist'),null);

let mode=scenario.startsWith('first-')?scenario.slice(6):'valid';
const requests=[],now=new Date().toISOString();
const progress={available:true,observed_at:now,source_root:'C:/fixture/MJobs',
 original:{pass:183,partial:82,not_run:101,total:366,accepted_percent:50},
 reference:{pass:19,partial:4,not_run:36,total:59,accepted_percent:32.2},
 git:{checkout_head_sha:'a'.repeat(40),checkout_branch:'main'},areas:[],priorities:[]};
const activity={available:true,read_only:true,observed_at:now,observation:'RECENT_ACTIVITY',
 latest_activity_utc:now,coverage:{partial:false,notes:[]},
 workspaces:[{workspace:'C:/fixture/current-worker',branch:'fix/current',head:'b'.repeat(40),
 changed_count:137,changed_files:['updated.py']},
 {workspace:'C:/fixture/unavailable-worker',branch:'fix/unavailable',head:null,
 changed_count:null,changed_files:[]}],
 sessions:[{workspace:'C:/fixture/current-worker',name:'Root agent',role:'root',
 model:'unknown',effort:'unknown',log_modified_utc:now,input_tokens:null,output_tokens:null}],tokens:null};
const context={console,Date,AbortSignal,location:{hostname:'127.0.0.1'},document,
 setInterval(){},window:{scrollX:0,scrollY:0,scrollTo(){},scrollBy(){}},
 fetch:async(url,options)=>{
  requests.push({url,options});
  assert.equal(options.method||'GET','GET','refresh must not dispatch an operation');
  let data;
  if(url==='/api/launcher/options')data={profiles:[],lanes:[]};
  else if(url==='/api/progress')data=mode==='valid'?progress:{available:false,error:'Fixture publication unavailable'};
  else if(url==='/api/sprints/active'){
   if(mode==='offline')throw Error('offline');
   data=mode==='incomplete'?{available:true,observation:'RECENT_ACTIVITY'}:activity;
  }else if(url==='/api/development-activity')data={available:false,reason:'Fixture delivery unavailable'};
  else throw Error('Unexpected fixture request '+url);
  return {ok:true,json:async()=>data};
 }};
vm.createContext(context);
vm.runInContext(fs.readFileSync(viewPath,'utf8'),context,{filename:viewPath});
assert.equal(typeof context.window.MJobsMissionView.render,'function');
vm.runInContext(fs.readFileSync(missionPath,'utf8'),context,{filename:missionPath});
(async()=>{
 await new Promise(resolve=>setImmediate(resolve));
 if(scenario.startsWith('first-')){
  assert.equal(holder.querySelector('table'),null);
  assert.equal(release.querySelector('.release-summary'),null);
  assert.equal(get('#externalSprintStatus').textContent,'Observer unavailable');
  assert.doesNotMatch(holder.innerHTML,/current-worker|unavailable-worker|137|0 recent|0 workspaces/);
  assert.match(holder.textContent,scenario==='first-offline'?/offline/i:/unavailable/i);
  assert.doesNotMatch(get('#releaseRefreshTime').textContent,/showing last/i);
  assert.doesNotMatch(release.textContent,/183/);
 }else{
  assert.match(holder.innerHTML,/current-worker/);
  assert.match(holder.innerHTML,/137/);
  assert.match(holder.innerHTML,/unavailable-worker/);
  assert.match(holder.textContent,/Unavailable|Unknown/);
  assert.match(holder.textContent,/Unknown in \/ Unknown out/);
  assert.doesNotMatch(holder.textContent,/0 input|0 output|0 uncommitted/);
  assert.equal(get('#externalSprintStatus').textContent,'Recent session activity');
  assert.match(release.textContent,/183/);
  assert.match(release.textContent,/C:\/fixture\/MJobs/);
  assert.match(get('#releaseRefreshTime').textContent,new RegExp(String(new Date().getFullYear())));
  const table=holder.querySelector('table'),summary=release.querySelector('.release-summary');
  const observed=holder.innerHTML,validated=release.innerHTML;
  assert.ok(table);assert.ok(summary);
  // Each scenario starts from its own valid observation. Incomplete data does
  // not pass through an offline state before exercising this transition.
  mode=scenario;
  if(scenario==='offline')await get('#missionRefresh').onclick();
  else await get('#refreshBtn').handlers.click();
  assert.equal(get('#externalSprintStatus').textContent,'Observer unavailable · showing last observation');
  assert.equal(holder.querySelector('table'),table);
  assert.equal(holder.innerHTML,observed);
  assert.equal(release.querySelector('.release-summary'),summary);
  assert.equal(release.innerHTML,validated);
  assert.match(get('#releaseRefreshTime').textContent,/Unavailable.*showing last validated evidence/i);
  assert.doesNotMatch(get('#externalSprintStatus').textContent,/Recent session activity|process observed/);
 }
 assert.match(get('#releaseRefreshTime').textContent,/Unavailable/i);
 assert.equal(requests.every(request=>request.options.cache==='no-store'),true);
 assert.equal(requests.filter(request=>request.url==='/api/sprints/active').length,scenario.startsWith('first-')?1:2);
 assert.equal(get('#launchStatus').textContent.trim(),'');
 console.log(JSON.stringify({scenario,observerStatus:get('#externalSprintStatus').textContent,requests:requests.length}));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@pytest.mark.parametrize("scenario", ["offline", "incomplete", "first-offline", "first-incomplete"])
def test_current_workspaces_unknown_counts_and_failed_refresh(scenario):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed for the UI regression")
    static = Path(__file__).resolve().parents[2] / "tools/agent_dashboard/static"
    index = static / "index.html"
    scripts = re.findall(r'<script\b[^>]*\bsrc="([^"]+)"', index.read_text(encoding="utf-8"))
    dependencies = [url.split("?", 1)[0] for url in scripts
                    if url.split("?", 1)[0] in {"/static/mission_view.js", "/static/mission.js"}]
    assert dependencies == ["/static/mission_view.js", "/static/mission.js"]
    result = subprocess.run(
        [node, "-e", SCRIPT, str(static / "mission_view.js"), str(static / "mission.js"),
         str(index), scenario],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["scenario"] == scenario
