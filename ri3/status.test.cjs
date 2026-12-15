const {test}=require("node:test"),assert=require("node:assert/strict"),{validateStatus}=require("./status.js");
const now=Date.parse("2026-12-16T02:00:00+09:00");
const base={schema:"ri3.jra.audit-status.v1",scope:"RI3_VERIFIED_LEDGER_COUNTS_ONLY",scheduled_acquisition_proven:false,audited_at:"2026-12-16T01:20:21+09:00",results:{verified_races:1,verified_runners:8},prerace:{verified_races:0,verified_runners:0}};
test("valid counts",()=>{assert.equal(validateStatus(base,now).stale,false);assert.equal(validateStatus(base,now+37*3600000).stale,true)});
test("invalid and future timestamps",()=>{for(const t of ["not a date","2026-12-17T02:00:00+09:00"]){assert.throws(()=>validateStatus({...base,audited_at:t},now))}});
test("counts and scope fail closed",()=>{for(const x of [{verified_races:1,verified_runners:0},{verified_races:0,verified_runners:1},{verified_races:1,verified_runners:19},{verified_races:-1,verified_runners:0}])assert.throws(()=>validateStatus({...base,results:x},now));assert.throws(()=>validateStatus({...base,scheduled_acquisition_proven:true},now));assert.throws(()=>validateStatus({...base,scope:"other"},now))});
