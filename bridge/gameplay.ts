import { Router } from "./baseRouter";
import { resolveRequestUser, assertGM } from "../../utils/permissions";

export const router = new Router("mcpGameplayRouter");
const PROTOCOL = "foundry-mcp-gameplay-1";
const ID = /^[A-Za-z0-9]{16}$/;
function check(ok: any, message: string): asserts ok { if (!ok) throw new Error(message); }
function fields(r: any, allowed: string[]) {
 check(r && typeof r === "object" && !Array.isArray(r), "Request object required");
 check(Object.keys(r).every(k => allowed.includes(k)), "Unknown gameplay field");
}
function compatible() {
 check(game.version === "14.368" && game.system.id === "dnd5e" && (game.system as any).version === "6.0.0", "Unsupported gameplay version");
 check(game.user?.isGM, "Paired GM required");
}
function formula(s: any) {
 check(typeof s === "string" && s.length <= 200, "Bounded formula required");
 check(/^(?:[1-9][0-9]?d(?:[1-9][0-9]{0,3})(?:kh1|kl1)?|[0-9]{1,4})(?:\s*[+-]\s*(?:[1-9][0-9]?d(?:[1-9][0-9]{0,3})(?:kh1|kl1)?|[0-9]{1,4}))*$/.test(s), "Unsupported formula grammar");
 const terms = [...s.matchAll(/([1-9][0-9]?)d([1-9][0-9]{0,3})/g)];
 check(terms.reduce((n,t)=>n+Number(t[1]),0)<=100 && terms.every(t=>Number(t[2])<=1000), "Dice limits exceeded");
 return s;
}
function combatState(c: any) {
 return {uuid:c.uuid, source:c.toObject(), turn_uuids:c.turns.map((t:any)=>t.uuid), skip_defeated:!!c.settings.skipDefeated};
}
router.addRoute({actionType:"mcp-gameplay-status", handler:async(data,context)=>{
 try {
  compatible();
  const {shouldReturn}=resolveRequestUser(data,context?.socketManager,"mcp-gameplay-status-result"); if(shouldReturn)return;
  check(game.combats!.contents.length<=100 && game.messages!.contents.length<=10000,"Gameplay collection limit exceeded");
  context?.socketManager?.send({type:"mcp-gameplay-status-result",requestId:data.requestId,success:true,
   data:{protocol:PROTOCOL,world_id:game.world.id,combats:game.combats!.contents.map(combatState),message_ids:game.messages!.contents.map((m:any)=>m.id),target_uuids:[...(game.user?.targets??[])].map((t:any)=>t.document.uuid)}});
 } catch (_) {context?.socketManager?.send({type:"mcp-gameplay-status-result",requestId:data.requestId,success:false,error:"Gameplay status unavailable"});}
}});
router.addRoute({actionType:"mcp-gameplay-roll",handler:async(data,context)=>{
 try {
  compatible();
  const {user,shouldReturn}=resolveRequestUser(data,context?.socketManager,"mcp-gameplay-roll-result");if(shouldReturn)return;if(user)assertGM(user,"roll gameplay");
  const r=data.request; fields(r,["kind","formula","actor_uuid","item_uuid","activity_id","stat","mode"]);
  check(["normal","advantage","disadvantage"].includes(r.mode),"Invalid roll mode");
  let rolls:any[]=[];
  if(r.kind==="formula") {
   check(r.mode==="normal","Formula determines dice mode");
   const roll=await new Roll(formula(r.formula)).evaluate();rolls=[roll];
  } else {
   check(/^(Actor\.[A-Za-z0-9]{16}|Scene\.[A-Za-z0-9]{16}\.Token\.[A-Za-z0-9]{16}\.Actor\.[A-Za-z0-9]{16})$/.test(r.actor_uuid),"Exact Actor UUID required");
   const actor:any=await fromUuid(r.actor_uuid);check(actor?.documentName==="Actor","Actor not found");
   const config:any={advantage:r.mode==="advantage",disadvantage:r.mode==="disadvantage"};
   const dialog={configure:false};const message={create:false};
   if(r.kind==="skill") {
    check(["acr","ani","arc","ath","dec","his","ins","itm","inv","med","nat","prc","prf","per","rel","slt","ste","sur"].includes(r.stat),"Invalid skill");
    rolls=await actor.rollSkill({...config,skill:r.stat},dialog,message);
   } else if(r.kind==="save"||r.kind==="check") {
    check(["str","dex","con","int","wis","cha"].includes(r.stat),"Invalid ability");
    rolls=r.kind==="save"?await actor.rollSavingThrow({...config,ability:r.stat},dialog,message):await actor.rollAbilityCheck({...config,ability:r.stat},dialog,message);
   } else {
    check(["attack","damage","healing"].includes(r.kind),"Invalid roll kind");
    check(!game.user?.targets.size,"Clear current targets before an isolated activity roll");
    check(typeof r.item_uuid==="string" && r.item_uuid.startsWith(actor.uuid+".Item.") && ID.test(r.item_uuid.split(".").at(-1)),"Exact owned Item required");
    const item=actor.items.get(r.item_uuid.split(".").at(-1));check(item?.uuid===r.item_uuid && ID.test(r.activity_id),"Item/activity identity mismatch");
    const activity=item.system.activities.get(r.activity_id);check(activity,"Activity absent");
    if(r.kind==="attack") {check(activity.type==="attack","Attack activity required");rolls=await activity.rollAttack(config,dialog,message);}
    else {check(r.kind==="healing"?activity.type==="heal":["attack","damage","save"].includes(activity.type),"Wrong activity type");rolls=await activity.rollDamage({isCritical:false},dialog,message);}
   }
  }
  check(Array.isArray(rolls)&&rolls.length>0&&rolls.length<=20,"Roll did not complete");
  const serialized=rolls.map((roll:any)=>({
   formula:roll.formula,total:roll.total,json:roll.toJSON(),
   dice:roll.dice.map((die:any)=>({faces:die.faces,results:die.results.map((v:any)=>({result:v.result,active:v.active!==false}))}))
  }));
  context?.socketManager?.send({type:"mcp-gameplay-roll-result",requestId:data.requestId,success:true,data:{protocol:PROTOCOL,rolls:serialized}});
 }catch(_){context?.socketManager?.send({type:"mcp-gameplay-roll-result",requestId:data.requestId,success:false,error:"Gameplay roll failed; inspect state before retrying"});}
}});
router.addRoute({actionType:"mcp-gameplay-combat",handler:async(data,context)=>{
 try{
  compatible();const {user,shouldReturn}=resolveRequestUser(data,context?.socketManager,"mcp-gameplay-combat-result");if(shouldReturn)return;if(user)assertGM(user,"manage gameplay combat");
  const r=data.request;fields(r,["action","combat_uuid","combatant_id"]);
  check(/^Combat\.[A-Za-z0-9]{16}$/.test(r.combat_uuid),"Exact Combat required");const c:any=game.combats!.get(r.combat_uuid.split(".")[1]);check(c,"Combat absent");
  if(r.action==="start"){check(c.round===0&&c.combatants.size>0,"Unstarted populated Combat required");await c.startCombat();}
  else if(r.action==="initiative") {check(ID.test(r.combatant_id)&&c.combatants.has(r.combatant_id),"Exact Combatant required");const roll=await c.combatants.get(r.combatant_id).getInitiativeRoll().evaluate();await c.setInitiative(r.combatant_id,roll.total);}
  else throw new Error("Unsupported action");
  context?.socketManager?.send({type:"mcp-gameplay-combat-result",requestId:data.requestId,success:true,data:{protocol:PROTOCOL,...combatState(c)}});
 }catch(_){context?.socketManager?.send({type:"mcp-gameplay-combat-result",requestId:data.requestId,success:false,error:"Gameplay combat failed; inspect state before retrying"});}
}});
