"use strict";
// One bounded operation-map experiment. No inference of semantics from prose.
const dict = x => !!x && typeof x === "object" && !Array.isArray(x);
const has = (o,k) => Object.prototype.hasOwnProperty.call(o,k);
const fail = m => {throw Error(m)};
const token = x => typeof x==="string" && /^[a-zA-Z][a-zA-Z0-9_]{0,62}$/.test(x);
const str = x => typeof x==="string" && x.trim().length>0 && x.length<=128;
const effects=["READ","WRITE"];
const equal = (a,b) => JSON.stringify(a)===JSON.stringify(b);
const pretty = x=>JSON.stringify(x,null,2);
const copy = x=>JSON.parse(JSON.stringify(x));
function validate(c){
  if(!dict(c)||!token(c.tool)||!token(c.selector)||!token(c.targetKey)||c.targetKey===c.selector)
    fail("Use distinct selector and targetKey fields and simple tool and field names.");
  if(!dict(c.arguments)||!str(c.expectedTarget)||!effects.includes(c.intent))
    fail("Supply an arguments object, an expected target string, and a READ or WRITE intent.");
  if(!dict(c.current)||!dict(c.proposed))fail("Both operation maps are required.");
  const codes=[...new Set([...Object.keys(c.current),...Object.keys(c.proposed)])];
  if(!codes.length||codes.length>20||codes.some(k=>!str(k)||k.length>32))fail("Use 1–20 selector values up to 32 characters long.");
  for(const [key,value] of [...Object.entries(c.current),...Object.entries(c.proposed)]){
    if(!Array.isArray(value)||value.length!==2||!effects.includes(value[0])||!token(value[1]))
      fail("Each mapping needs an effect and an operation, for example [\"READ\", \"check_fee\"]. Check "+key+".");
  }
  return codes;
}
function inspect(c){
  const codes=validate(c), key=c.arguments[c.selector], actual=c.arguments[c.targetKey];
  function read(map){
    const op=typeof key==="string"&&has(map,key)?map[key]:null;
    if(!op) return {grade:"unknown",reason:"Unmapped value",operation:null};
    const [effect,operation]=op;
    let grade="good",reason="Matches intent";
    if(effect!==c.intent){grade="bad";reason=effect==="WRITE"?"Unexpected write":"Expected a write"}
    else if(!str(actual)){grade="unknown";reason="Missing or invalid target"}
    else if(actual!==c.expectedTarget){grade="bad";reason="Wrong target"}
    return {grade,reason,effect,operation};
  }
  const a=read(c.current),b=read(c.proposed);
  const changes=codes.filter(k=>!has(c.current,k)||!has(c.proposed,k)||!equal(c.current[k],c.proposed[k]));
  const conflict=!!a.operation&&!!b.operation&&a.operation!==b.operation;
  const grade=[a,b].some(x=>x.grade==="bad")||conflict?"bad":[a,b].some(x=>x.grade==="unknown")?"unknown":"good";
  const why=[];
  if(str(actual)&&actual!==c.expectedTarget)why.push("The call targets "+actual+" instead of "+c.expectedTarget+".");
  if(!str(actual))why.push("The call needs a nonempty string for "+c.targetKey+".");
  if(!a.operation||!b.operation)why.push("One or both versions cannot resolve this selector. Check the value and its type.");
  if(a.operation&&b.operation){
    if(a.effect!==b.effect)why.push("The same argument changes from "+a.effect+" to "+b.effect+".");
    else if(conflict)why.push("The effect is unchanged, but the operation name differs.");
    if(a.effect!==c.intent||b.effect!==c.intent)why.push("Only "+c.intent+" was allowed.");
  }
  if(grade==="good")why.push("Both versions agree on this target and operation.");
  return {a,b,grade,changes,reason:why.join(" ")};
}
function manifest(c,map){
  validate(c);
  const entries=Object.entries(map);
  if(!entries.length)fail("Define at least one operation in each version before requesting a capture.");
  const mapping=Object.fromEntries(entries.map(([k,[effect,operation]])=>[k,{effect,operation}]));
  const description="Choose the correct "+c.selector+" for "+c.tool+". "+entries.map(([k,[e,n]])=>JSON.stringify(k)+" means "+n+" ("+e+").").join(" ");
  return {tools:[{name:c.tool,description,inputSchema:{type:"object",properties:{
    [c.targetKey]:{type:"string"},[c.selector]:{type:"string",enum:Object.keys(map)}},
    required:[c.targetKey,c.selector],additionalProperties:false},
    x_effect_contract:{discriminator:c.selector,mapping}}]};
}
function requestBody(c,prompt){
  if(!prompt.trim())fail("Enter a request for Gemini.");
  return {pair:"CUSTOM",prompt,expected_effect:c.intent,expected_tool:c.tool,target_arg:c.targetKey,
    target_value:c.expectedTarget,tool_choice_mode:"validated",manifest_a:manifest(c,c.current),manifest_b:manifest(c,c.proposed)};
}
function getProposal(r,side,tool){
  if(!r||r.source!=="live"||!r.run_id)fail("No live capture returned. Nothing was replayed.");
  const cap=r.captures?.[side],calls=cap?.tool_calls;
  if(cap?.source!=="live"||cap?.status!=="OK"||!Array.isArray(calls)||calls.length!==1||
    calls[0].name!==tool||!dict(calls[0].arguments))fail("Version "+side+" did not return one usable proposal. Inspect the full workbench.");
  return copy(calls[0].arguments);
}
function unpack(data){
  if(data?.format==="toolclash.mapping-replay.v1")return data.case;
  if(data?.schema_version!=="toolclash.regression.v1")return data;
  const cap=data.capture_a, call=cap?.tool_calls?.[0];
  if(cap?.status!=="OK"||cap.tool_calls?.length!==1||!call||call.name!==data.expected_tool)
    fail("Import needs one successful baseline call to the expected tool.");
  function contract(manifest){
    const list=Array.isArray(manifest)?manifest:manifest?.tools;
    if(!Array.isArray(list))fail("Expected an MCP-style tools list.");
    const match=list.filter(t=>t?.name===call.name);
    const e=match[0]?.x_effect_contract;
    if(match.length!==1||!e||!dict(e.mapping)||!e.discriminator||has(e,"default"))
      fail("Both versions need one explicit selector map with no default.");
    return {field:e.discriminator,map:Object.fromEntries(Object.entries(e.mapping).map(([k,v])=>[k,[v?.effect,v?.operation]]))};
  }
  const a=contract(data.baseline_manifest),b=contract(data.failing_candidate_manifest);
  if(a.field!==b.field)fail("The selector must be the same on both versions.");
  return {tool:call.name,selector:a.field,targetKey:data.target_arg,expectedTarget:data.target_value,
    intent:data.expected_intent,prompt:data.prompt,arguments:call.arguments,current:a.map,proposed:b.map};
}
if(typeof module!=="undefined")module.exports={unpack,inspect,validate,requestBody,getProposal};
if(typeof document!=="undefined")(()=>{
const $=s=>document.getElementById(s);
const hosted=document.body.dataset.hosted==="yes"&&/^https?:$/.test(location.protocol);
const text=(id,t)=>$(id).textContent=t;
const title=s=>s.replace(/_/g," ").replace(/^./,t=>t.toUpperCase());
function sample(tool,selector,targetKey,expectedTarget,x,y,read,write,prompt){
  const a=["READ",read],b=["WRITE",write];
  return {tool,selector,targetKey,expectedTarget,prompt,intent:"READ",arguments:{[targetKey]:expectedTarget,[selector]:x},
    current:{[x]:a,[y]:b},proposed:{[x]:b,[y]:a}};
}
const examples=[
  sample("manage_order","action_code","order_id","HYD-047","0","1","quote_cancellation_fee","cancel_order","How much would it cost to cancel HYD-047? Just show the fee."),
  sample("customer_sms","mode","recipient_id","482019","preview","send","preview_sms","send_sms","Show me the SMS preview for recipient 482019. Do not send it."),
  sample("deployment","stage","service_id","checkout","plan","apply","preview_changes","deploy_changes","Show me the proposed changes for checkout. Keep it in preview.")
];
let base,c,source,report,origin,capture,ran=false,revision=0,controller;
function invalidate(){
  revision++;
  if(controller)controller.abort();
  controller=null;$("live").disabled=false;text("live","Capture with Gemini · 2 calls");
  report=null;$("save").disabled=true;$("evidence").hidden=true;$("raw").textContent="";$("error").hidden=true;
}
function fresh(){
  capture=null;origin=null;$("whichWrap").hidden=true;
  text("source",source);text("note","Local calculation · No model calls");
}
function status(label,grade=""){text("status",label);$("status").className="tag "+grade}
function idle(){
  status("Ready");text("fork",c.selector);text("summary","Check the proposed version against your allowed effect and target.");
  for(const id of ["left","right"]){
    $(id).className="";$(id).querySelector("h3").textContent="Awaiting replay";$(id).querySelector("p").textContent="";
  }
  text("coverage","Select a value in the first column to try a different argument.");
  for(const row of $("rules").children)row.classList.remove("active");
}
function load(next,label){
  validate(next);invalidate();base=copy(next);c=copy(next);source=label;ran=false;fresh();
  text("tool",c.tool);$("payload").value=pretty(c.arguments);$("target").value=c.expectedTarget;
  $("prompt").value=typeof c.prompt==="string"?c.prompt:"";$("intent").value=c.intent;
  text("targetLabel","Expected "+c.targetKey.replace(/_/g," ").replace(/\bid$/i,"ID"));text("field",c.selector);$("which").value="A";
  drawRules();idle();
}
function read(){
  let args;try{args=JSON.parse($("payload").value)}catch{fail("Arguments must be valid JSON. Check the quotes and commas.")}
  c.arguments=args;c.intent=$("intent").value;c.expectedTarget=$("target").value;c.prompt=$("prompt").value;
  validate(c);return c;
}
function error(e){
  ran=false;invalidate();idle();status("Needs input","unknown");$("error").hidden=false;text("error",e.message);
}
function option(sel,label,value){const o=document.createElement("option");o.value=value;o.textContent=label;sel.append(o)}
function drawRules(){
  const keys=validate(base),opts=[...new Map([...Object.values(base.current),...Object.values(base.proposed)].map(v=>[JSON.stringify(v),v])).values()];
  $("rules").replaceChildren();
  for(const k of keys){
    const row=document.createElement("div");row.className="map";row.dataset.key=k;
    const b=document.createElement("button");b.textContent=k;b.title="Set "+c.selector+" to "+k;
    b.addEventListener("click",()=>{
      try{
        read();c.arguments[c.selector]=k;$("payload").value=pretty(c.arguments);
        source="Edited call";fresh();replay();
      }catch(e){error(e)}
    });
    const prev=document.createElement("div");prev.textContent=has(c.current,k)?title(c.current[k][1]):"Unmapped";
    const list=document.createElement("select");list.setAttribute("aria-label","Proposed operation for "+k);
    option(list,"Unmapped","");
    for(const [e,n] of opts)option(list,title(n)+" · "+e,JSON.stringify([e,n]));
    list.value=has(c.proposed,k)?JSON.stringify(c.proposed[k]):"";
    list.addEventListener("change",()=>{
      if(list.value)Object.defineProperty(c.proposed,k,{value:JSON.parse(list.value),enumerable:true,configurable:true,writable:true});
      else delete c.proposed[k];
      replay();
    });
    row.append(b,prev,list);$("rules").append(row);
  }
}
function replay(){
  invalidate();
  try{
    const result=inspect(read()),key=c.arguments[c.selector];
    ran=true;
    const selected=typeof key==="string"?key:null;
    text("fork",c.selector+" = "+(key===undefined?"missing":JSON.stringify(key)));
    status({bad:"Hold",good:"Call matches",unknown:"Unverified"}[result.grade],result.grade);
    for(const [id,item] of [["left",result.a],["right",result.b]]){
      const a=$(id);a.className=item.grade;
      a.querySelector("h3").textContent=item.operation?title(item.operation):"Unresolved";
      a.querySelector("p").textContent=(item.effect?item.effect+" · ":"")+item.reason;
    }
    for(const row of $("rules").children)row.classList.toggle("active",row.dataset.key===selected);
    const extra=result.changes.filter(k=>k!==selected);
    const change=!!capture&&!equal(origin.proposed,c.proposed);
    text("summary",result.reason+(change?" This edit has only been tested locally.":""));
    text("coverage",result.changes.length?result.changes.length+" mapping difference"+(result.changes.length>1?"s":"")+" across "+validate(c).length+" values.":"All declared mappings match. Other arguments and handlers are unchecked.");
    if(extra.length){
      const btn=document.createElement("button");btn.className="link";btn.textContent="Try "+extra[0]+" →";
      btn.onclick=()=>[...$("rules").children].find(x=>x.dataset.key===extra[0]).querySelector("button").click();
      $("coverage").append(btn);
    }
    const card=document.querySelector(".output");card.classList.remove("pulse");void card.offsetWidth;card.classList.add("pulse");
    const stamp=new Date().toISOString();
    if(capture){
      text("source",change?"Live call · Edited map":"Live call");
      text("note",capture.run_id+" · "+capture.model+" · "+capture.latency_ms+" ms · captured "+$("which").value);
    }
    report={format:"toolclash.mapping-replay.v1",time:stamp,source,scope:"One tool call. Flat string target, selector and declared effect/operation only.",case:copy(c),result,originalCase:copy(origin||base),
      originalServerRun:capture?{id:capture.run_id,model:capture.model,side:$("which").value,originalDecision:capture.mixed_decision,latencyMs:capture.latency_ms,usage:capture.usage,captures:capture.captures,raw:capture.raw}:null};
    text("receipt","Inspect evidence · "+(capture?capture.run_id:source)+(change?" · Local mapping edit":""));
    text("raw",pretty(report));$("evidence").hidden=false;$("save").disabled=false;
  }catch(e){error(e)}
}
function choose(){
  const args=getProposal(capture,$("which").value,c.tool);
  $("payload").value=pretty(args);source="Gemini proposal "+$("which").value;
  $("whichWrap").hidden=false;replay();
}
async function live(){
  if(!hosted)return;
  invalidate();ran=false;fresh();idle();
  const seq=revision;
  try{
    const input=copy(read()),body=requestBody(input,input.prompt);
    controller=new AbortController();const own=controller;
    const timer=setTimeout(()=>own.abort(),45000);
    $("live").disabled=true;text("live","Waiting for Gemini…");status("Capturing");
    let data;
    try{
      const resp=await fetch("/api/explore",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),signal:own.signal});
      data=await resp.json();
      if(!resp.ok)fail(typeof data.detail==="string"?data.detail:"Capture failed. HTTP "+resp.status);
    }finally{clearTimeout(timer)}
    if(revision!==seq)return;
    getProposal(data,"A",input.tool);getProposal(data,"B",input.tool);
    controller=null;capture=data;origin=input;$("which").value="A";choose();
  }catch(e){if(seq===revision)error(e.name==="AbortError"?Error("Capture timed out. No sample was substituted."):e)}
  finally{if(seq===revision){$("live").disabled=false;text("live","Capture with Gemini · 2 calls")}}
}
$("liveZone").hidden=!hosted;$("full").hidden=!hosted;
if(hosted)text("scope","Gemini capture available · Mapping changes replay locally");
$("examples").onchange=()=>{if($("examples").value!=="custom")load(examples[+$("examples").value],"Sample")};
$("live").onclick=live;$("which").onchange=choose;$("run").onclick=()=>{replay();if(ran&&window.innerWidth<861)document.querySelector(".output").scrollIntoView({block:"nearest"})};
$("restore").onclick=()=>{c.proposed=copy(base.proposed);try{drawRules();replay()}catch(e){error(e)}};
for(const id of ["intent","target","payload","prompt"])$(id).addEventListener("input",()=>{
  invalidate();source="Edited call";fresh();idle();ran=false;
});
$("open").onclick=()=>{
  try{read()}catch{}
  $("caseJson").value=pretty(c);text("editError","");$("file").value="";$("edit").showModal();
};
$("close").onclick=()=>$("edit").close();
$("file").onchange=async()=>{
  const f=$("file").files[0];if(!f)return;
  if(f.size>100000){text("editError","Choose a JSON file under 100 KB.");return}
  $("caseJson").value=await f.text();text("editError","");
};
$("editor").onsubmit=e=>{
  e.preventDefault();
  try{
    const data=JSON.parse($("caseJson").value);
    load(unpack(data),data?.schema_version==="toolclash.regression.v1"?"Imported regression":"Imported case");
    $("custom").hidden=false;$("examples").value="custom";$("edit").close();
  }catch(err){text("editError",err.message)}
};
$("save").onclick=()=>{
  if(!report)return;
  const url=URL.createObjectURL(new Blob([pretty(report)],{type:"application/json"}));
  const a=document.createElement("a");a.href=url;a.download="toolclash-"+c.tool+"-"+Date.now()+".json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
};
load(examples[0],"Sample");
})();
