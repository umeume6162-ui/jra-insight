"use strict";
function validateStatus(v, now=Date.now()){
  if(!v||v.schema!=="ri3.jra.audit-status.v1"||v.scope!=="RI3_VERIFIED_LEDGER_COUNTS_ONLY"||v.scheduled_acquisition_proven!==false)throw Error("invalid schema");
  if(typeof v.audited_at!=="string"||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00$/.test(v.audited_at))throw Error("invalid time");
  const t=Date.parse(v.audited_at);
  if(!Number.isFinite(t)||t>now+300000)throw Error("invalid timestamp");
  for(const k of ["results","prerace"]){const x=v[k];if(!x||!Number.isSafeInteger(x.verified_races)||!Number.isSafeInteger(x.verified_runners)||x.verified_races<0||x.verified_runners<x.verified_races||x.verified_runners>x.verified_races*18)throw Error("invalid counts");}
  if(v.result_quality!==undefined){const q=v.result_quality;const names=["legacy_recorded_races","official_capture_races","prior_unclassified_races","missing_horse_ids","source_linkage_pending_runners"];if(!q||names.some(k=>!Number.isSafeInteger(q[k])||q[k]<0)||q.legacy_recorded_races+q.official_capture_races+q.prior_unclassified_races!==v.results.verified_races||q.missing_horse_ids>v.results.verified_runners||q.source_linkage_pending_runners>v.results.verified_runners)throw Error("invalid quality counts");}
  if(v.nar!==undefined){
    const n=v.nar;if(!n||n.scheduled_acquisition_proven!==false)throw Error("invalid NAR schema");
    for(const key of ["results","prerace"]){
      const x=n[key];if(!x)throw Error("missing NAR audit");
      if(x.audit_state==="UNVERIFIED"){if(x.counts!==null)throw Error("unverified NAR counts");continue;}
      if(key==="results"?x.audit_state!=="VERIFIED":!["HEADER_ONLY","LIMITED_RECEIPT_VERIFIED"].includes(x.audit_state))throw Error("invalid NAR audit state");
      const c=x.counts;
      if(!c||!Number.isSafeInteger(c.verified_races)||!Number.isSafeInteger(c.verified_runners)||c.verified_races<0||c.verified_runners<c.verified_races||c.verified_runners>18*c.verified_races)throw Error("invalid NAR counts");
      if(x.audit_state==="HEADER_ONLY"&&(c.verified_races!==0||c.verified_runners!==0))throw Error("unsupported NAR prerace counts");
      if(x.audit_state==="LIMITED_RECEIPT_VERIFIED"&&(c.verified_races!==96||c.verified_runners!==1026))throw Error("invalid limited receipt counts");
    }
  }
  return {...v,stale:now-t>36*3600000};
}
function formatQuality(v){
  const q=v?.result_quality;
  const num=n=>n.toLocaleString("ja-JP");
  if(!q)return {legacy:"—",official:"—",prior:"—",idRate:"—",idDetail:"",source:"",state:"品質集計は未確認"};
  const total=v.results.verified_runners, present=total-q.missing_horse_ids;
  return {legacy:num(q.legacy_recorded_races)+"R",official:num(q.official_capture_races)+"R",prior:num(q.prior_unclassified_races)+"R",
    idRate:total?(present/total*100).toFixed(1)+"%":"—",
    idDetail:num(present)+"/"+num(total)+"頭行・未記録 "+num(q.missing_horse_ids)+"頭行",
    source:"出典結合保留 "+num(q.source_linkage_pending_runners)+"頭行",
    state:"馬ID記録率はIDの有無のみ。近走・血統の結合済み率とは異なります。"};
}
if(typeof module!=="undefined")module.exports={validateStatus,formatQuality};
if(typeof document!=="undefined"){
 const el=id=>document.getElementById(id);
 const qualityFields={legacy:"quality-legacy",official:"quality-official",prior:"quality-prior",idRate:"quality-id-rate",idDetail:"quality-id-detail",source:"quality-source",state:"quality-state"};
 function renderQuality(v){const q=formatQuality(v);for(const [k,id] of Object.entries(qualityFields))el(id).textContent=q[k];}
 let pending=false;
 async function load(){
  if(pending)return;pending=true;el("refresh").disabled=true;
  for(const id of ["results","prerace","nar-results","nar-prerace"])el(id).textContent="—";
  for(const id of ["result-runners","card-runners","nar-result-runners","nar-card-runners"])el(id).textContent="";
  renderQuality(null);el("quality-state").textContent="品質集計を確認中";
  el("status").textContent="監査済み集計を確認中";
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),10000);
  try{const r=await fetch("./public-status.json",{cache:"no-store",credentials:"omit",signal:controller.signal});if(!r.ok)throw Error("HTTP");const v=validateStatus(await r.json());for(const [key,id] of [["results","result-runners"],["prerace","card-runners"]]){el(key).textContent=v[key].verified_races.toLocaleString("ja-JP")+"R";el(id).textContent=v[key].verified_runners.toLocaleString("ja-JP")+"頭行";}renderQuality(v);for(const [key,id,detail] of [["results","nar-results","nar-result-runners"],["prerace","nar-prerace","nar-card-runners"]]){const a=v.nar?.[key];if(a?.counts){el(id).textContent=a.counts.verified_races.toLocaleString("ja-JP")+"R";el(detail).textContent=a.counts.verified_runners.toLocaleString("ja-JP")+"頭行"+(a.audit_state==="HEADER_ONLY"?"｜見出しのみ・収集未確立":a.audit_state==="LIMITED_RECEIPT_VERIFIED"?"｜前日受領・限定正式・研究利用保留":"");}else{el(detail).textContent="監査未確認";}}el("status").textContent=(v.stale?"監査情報が古くなっています。最終監査：":"最終監査：")+v.audited_at.replace("T"," ").replace("+09:00"," JST")+"｜定時収集未証明";
  }catch(_){renderQuality(null);el("status").textContent="監査済み集計を確認できません。未確認を0件とは扱いません。";}
  finally{clearTimeout(timer);pending=false;el("refresh").disabled=false;}
 }
 el("refresh").addEventListener("click",load);load();
}