import { Router } from "./baseRouter";
import { resolveRequestUser, assertGM } from "../../utils/permissions";

export const router = new Router("mcpLibraryRouter");
const PROTOCOL = "foundry-mcp-library-1";
const MODULE = "foundry-rest-api";
const KEY = "mcpManagedPacks";
const KINDS = ["Actor", "Item", "JournalEntry", "RollTable"];
const WORLD = /^(Actor|Item|JournalEntry|RollTable)\.[A-Za-z0-9]{16}$/;
const PACK = /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/;
const SOURCE = /^Compendium\.([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\.(Actor|Item|JournalEntry|RollTable)\.([A-Za-z0-9]{16})$/;
Hooks.once("init", () => game.settings.register(MODULE, KEY, {scope:"world", config:false, type:Object, default:{}}));
function check(ok:any, message:string): asserts ok { if (!ok) throw new Error(message); }
function fields(r:any, allowed:string[]) {
 check(r && typeof r === "object" && !Array.isArray(r), "Request required");
 check(Object.keys(r).every(k=>allowed.includes(k)), "Unknown library field");
}
function registry():any { return game.settings.get(MODULE, KEY); }
function managed(pack:any) {
 return pack.metadata.packageType === "world" && registry()[pack.collection] === pack.documentName;
}
function metadata(p:any) {return {id:p.collection, label:p.title, document_type:p.documentName, package_type:p.metadata.packageType, locked:p.locked, ownership:p.ownership, managed:managed(p)};}
function name(value:any) {check(typeof value === "string" && value.trim().length>0 && value.length<=100,"Name required");return value.trim();}
async function signature(plan:any) {
 const bytes=new TextEncoder().encode(JSON.stringify(plan));
 check(bytes.length<=1048576,"Library plan exceeds 1 MiB");
 return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes))).map(b=>b.toString(16).padStart(2,"0")).join("");
}
async function prepare(r:any):Promise<any> {
 let source:any=null, destination:any=null, changes:any=null, dependencies:any={};
 if(r.action==="pack_create") {
  fields(r,["action","name","label","document_type"]);
  check(/^mcp-[a-z0-9-]{1,50}$/.test(r.name) && KINDS.includes(r.document_type),"MCP pack name/type required");
  name(r.label);check(!game.packs.has("world."+r.name),"Pack already exists");
  check(!registry()["world."+r.name],"Managed pack registry collision");
  changes={name:r.name,label:r.label,type:r.document_type,system:game.system.id,ownership:{PLAYER:"NONE",TRUSTED:"NONE",ASSISTANT:"OWNER"}};
 } else if(r.action==="import") {
  fields(r,["action","source_uuid","name","folder_uuid"]);
  const match=SOURCE.exec(r.source_uuid);check(match,"Exact supported compendium UUID required");
  const pack:any=game.packs.get(match[1]);check(pack?.documentName===match[2],"Pack type mismatch");
  const doc:any=await pack.getDocument(match[3]);check(doc?.uuid===r.source_uuid,"Source absent");
  const collection:any=game.collections.get(doc.documentName);const clean=name(r.name);
  check(!collection.contents.some((d:any)=>d.name.trim().toLowerCase()===clean.toLowerCase() || d.getFlag(MODULE,"mcpSourceUuid")===doc.uuid),"World source/name collision");
  let folder:any=null;
  if(r.folder_uuid!==null) {check(/^Folder\.[A-Za-z0-9]{16}$/.test(r.folder_uuid),"Exact folder required");folder=game.folders!.get(r.folder_uuid.split(".")[1]);check(folder?.type===doc.documentName,"Folder type mismatch");}
  source={uuid:doc.uuid,data:doc.toObject()};destination={kind:doc.documentName,folder:folder?.toObject()??null};
  changes=collection.fromCompendium(doc,{keepId:false,clearFolder:true,clearSort:true,clearState:true,clearOwnership:true});
  changes.name=clean;changes.folder=folder?.id??null;
  foundry.utils.setProperty(changes,`flags.${MODULE}.mcpSourceUuid`,doc.uuid);
  dependencies.pack=metadata(pack);
 } else if(r.action==="export") {
  fields(r,["action","source_uuid","pack_id"]);
  check(WORLD.test(r.source_uuid) && PACK.test(r.pack_id),"Exact world source and pack required");
  const doc:any=await fromUuid(r.source_uuid);check(doc?.uuid===r.source_uuid && !doc.pack && !doc.parent,"World source absent");
  const pack:any=game.packs.get(r.pack_id);check(pack && managed(pack) && !pack.locked && pack.documentName===doc.documentName,"Writable matching MCP pack required");
  const index=await pack.getIndex({fields:[`flags.${MODULE}.mcpSourceUuid`]});
  check(!index.contents.some((d:any)=>d.name.trim().toLowerCase()===doc.name.trim().toLowerCase() || foundry.utils.getProperty(d,`flags.${MODULE}.mcpSourceUuid`)===doc.uuid),"Pack source/name collision");
  source={uuid:doc.uuid,data:doc.toObject()};destination=metadata(pack);
  changes=doc.toCompendium(pack,{keepId:false,clearFolder:true,clearOwnership:true});
  delete changes._id;changes.folder=null;
  foundry.utils.setProperty(changes,`flags.${MODULE}.mcpSourceUuid`,doc.uuid);
 } else if(r.action==="export_delete") {
  fields(r,["action","uuid"]);const match=SOURCE.exec(r.uuid);check(match,"Exact exported UUID required");
  const pack:any=game.packs.get(match[1]);check(pack && managed(pack) && !pack.locked,"Writable MCP pack required");
  const doc:any=await pack.getDocument(match[3]);check(doc?.uuid===r.uuid && WORLD.test(doc.getFlag(MODULE,"mcpSourceUuid")),"MCP export required");
  source={uuid:doc.uuid,data:doc.toObject()};destination=metadata(pack);
 } else if(r.action==="pack_delete") {
  fields(r,["action","pack_id"]);check(PACK.test(r.pack_id),"Exact pack required");const pack:any=game.packs.get(r.pack_id);
  check(pack && managed(pack) && !pack.locked,"Writable MCP pack required");await pack.getIndex();
  check(pack.index.size===0 && pack.folders.size===0,"Only empty MCP packs may be deleted");destination=metadata(pack);
 } else throw new Error("Unsupported library action");
 return {protocol:PROTOCOL,world_id:game.world.id,operation:r,source,destination,changes,dependencies};
}
for(const write of [false,true]) router.addRoute({actionType:write?"mcp-library-write":"mcp-library-read",handler:async(data,context)=>{
 const type=write?"mcp-library-write-result":"mcp-library-read-result";
 let uuid:string|null=null;
 try {
  check(game.version==="14.368" && game.system.id==="dnd5e" && (game.system as any).version==="6.0.0" && game.user?.isGM,"Compatible paired GM required");
  const {user,shouldReturn}=resolveRequestUser(data,context?.socketManager,type);if(shouldReturn)return;if(user)assertGM(user,"manage library");
  const r=data.request;
  if(!write && r?.action==="packs") {
   fields(r,["action"]);check(game.packs.size<=500,"Pack limit exceeded");
   context?.socketManager?.send({type,requestId:data.requestId,success:true,data:{protocol:PROTOCOL,world_id:game.world.id,packs:game.packs.contents.filter((p:any)=>KINDS.includes(p.documentName)).map(metadata)}});return;
  }
  if(!write && r?.action==="document") {
   fields(r,["action","uuid"]);check(WORLD.test(r.uuid) || SOURCE.test(r.uuid),"Exact transfer document required");
   const doc:any=await fromUuid(r.uuid);check(doc?.uuid===r.uuid,"Document absent");
   const source=doc.toObject();check(new TextEncoder().encode(JSON.stringify(source)).length<=1048576,"Document exceeds 1 MiB");
   context?.socketManager?.send({type,requestId:data.requestId,success:true,data:{protocol:PROTOCOL,world_id:game.world.id,uuid:doc.uuid,source}});return;
  }
  const plan=await prepare(r);const sha256=await signature(plan);
  if(!write) {context?.socketManager?.send({type,requestId:data.requestId,success:true,data:{plan,sha256}});return;}
  check(data.expectedSha256===sha256,"Library preview stale");
  let result:any;
  if(r.action==="pack_create") {
   const pack=await (foundry as any).documents.collections.CompendiumCollection.createCompendium(plan.changes);
   check(pack?.collection==="world."+r.name,"Pack creation incomplete");uuid="Compendium."+pack.collection;
   await game.settings.set(MODULE,KEY,{...registry(),[pack.collection]:pack.documentName});result=metadata(pack);
  } else if(r.action==="import" || r.action==="export") {
   const pack=r.action==="export"?game.packs.get(r.pack_id):null;
   const kind=r.action==="export"?pack!.documentName:plan.destination.kind;
   const cls:any=game.collections.get(kind)!.documentClass;
   const doc=await cls.create(plan.changes,{keepId:false,pack:pack?.collection,renderSheet:false});check(doc,"Creation incomplete");uuid=doc.uuid;result=doc.toObject();
  } else if(r.action==="export_delete") {
   const doc:any=await fromUuid(r.uuid);await doc.delete();uuid=r.uuid;
   check(!(await fromUuid(r.uuid)),"Export remains");result={deleted:true};
  } else {
   const pack:any=game.packs.get(r.pack_id);await pack.deleteCompendium();uuid="Compendium."+r.pack_id;
   check(!game.packs.has(r.pack_id),"Pack remains");const entries={...registry()};delete entries[r.pack_id];await game.settings.set(MODULE,KEY,entries);result={deleted:true};
  }
  context?.socketManager?.send({type,requestId:data.requestId,success:true,data:{protocol:PROTOCOL,world_id:game.world.id,uuid,result}});
 } catch(_) {context?.socketManager?.send({type,requestId:data.requestId,success:false,error:write?"Library write incomplete; inspect targets before retrying":"Library request rejected",uuid});}
}});
