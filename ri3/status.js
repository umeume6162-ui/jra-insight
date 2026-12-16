"use strict";
function validateStatus(v, now=Date.now()){
  if(!v||v.schema!=="ri3.jra.audit-status.v1"||v.scope!=="RI3_VERIFIED_LEDGER_COUNTS_ONLY"||v.scheduled_acquisition_proven!==false)throw Error("invalid schema");
  if(typeof v.audited_at!=="string"||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00$/.test(v.audited_at))throw Error("invalid time");
  const t=Date.parse(v.audited_at);
  if(!Number.isFinite(t)||t>now+300000)throw Error("invalid timestamp");
  for(const k of ["results","prerace"]){const x=v[k];if(!x||!Number.isSafeInteger(x.verified_races)||!Number.isSafeInteger(x.verified_runners)||x.verified_races<0||x.verified_runners<x.verified_races||x.verified_runners>x.verified_races*18)throw Error("invalid counts");}
  if(v.result_quality!==undefined){const q=v.result_quality;const names=["legacy_recorded_races","official_capture_races","prior_unclassified_races","missing_horse_ids","source_linkage_pending_runners"];if(!q||names.some(k=>!Number.isSafeInteger(q[k])||q[k]<0)||q.legacy_recorded_races+q.official_capture_races+q.prior_unclassified_races!==v.results.verified_races||q.missing_horse_ids>v.results.verified_runners||q.source_linkage_pending_runners>v.results.verified_runners)throw Error("invalid quality counts");}
  return {...v,stale:now-t>36*3600000};
}
if(typeof module!=="undefined")module.exports={validateStatus};
if(typeof document!=="undefined"){
 const el=id=>document.getElementById(id);
 let pending=false;
 async function load(){
  if(pending)return;pending=true;el("refresh").disabled=true;
  for(const id of ["results","prerace"])el(id).textContent="—";
  for(const id of ["result-runners","card-runners"])el(id).textContent="";
  el("status").textContent="監査済み集計を確認中";
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),10000);
  try{const r=await fetch("./public-status.json",{cache:"no-store",credentials:"omit",signal:controller.signal});if(!r.ok)throw Error("HTTP");const v=validateStatus(await r.json());for(const [key,id] of [["results","result-runners"],["prerace","card-runners"]]){el(key).textContent=v[key].verified_races.toLocaleString("ja-JP")+"R";el(id).textContent=v[key].verified_runners.toLocaleString("ja-JP")+"頭行";}if(v.result_quality){const q=v.result_quality;el("result-runners").textContent+="｜旧移行 "+q.legacy_recorded_races.toLocaleString("ja-JP")+"R・馬ID未補完 "+q.missing_horse_ids.toLocaleString("ja-JP")+"頭行";}el("status").textContent=(v.stale?"監査情報が古くなっています。最終監査：":"最終監査：")+v.audited_at.replace("T"," ").replace("+09:00"," JST")+"｜定時収集未証明";
  }catch(_){el("status").textContent="監査済み集計を確認できません。未確認を0件とは扱いません。";}
  finally{clearTimeout(timer);pending=false;el("refresh").disabled=false;}
 }
 el("refresh").addEventListener("click",load);load();
}