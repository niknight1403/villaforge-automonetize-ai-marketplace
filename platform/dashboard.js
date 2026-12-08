"use strict";
const el=id=>document.getElementById(id);
let token="",timer=null,generation=0;
const money=x=>x==null?"Nicht erfasst":new Intl.NumberFormat("de-DE",{style:"currency",currency:"USD"}).format(Number(x)/100);
const number=x=>new Intl.NumberFormat("de-DE").format(x);
function items(id,values){const list=el(id);list.replaceChildren();for(const value of values){const li=document.createElement("li");li.textContent=value;list.append(li)}}
async function refresh(){
  const current=generation;
  if(!token)return;
  try{
    const r=await fetch("/control/snapshot",{headers:{Authorization:"Bearer "+token},cache:"no-store"});
    if(!r.ok)throw Error("HTTP "+r.status);
    const d=await r.json();
    if(current!==generation)return;
    el("mrr").textContent=money(d.recurring.test_gross_mrr_cents);
    el("arr").textContent=money(d.recurring.test_gross_arr_cents);
    el("cost").textContent=money(d.recorded_cost_cents);
    el("success").textContent=number(d.usage.succeeded)+" / "+number(d.usage.attempts);
    el("credits").textContent=number(d.usage.prepaid_units);
    el("time").textContent="Datenstand: "+new Date(d.as_of).toLocaleString("de-DE");
    items("villas",d.villas.map(x=>x.state+": "+number(x.total)));
    items("alerts",d.alerts.length?d.alerts.map(x=>x.code+": "+number(x.count)):["Keine aktuellen Warnungen"]);
    items("costs",d.costs.map(x=>x.category+": "+money(x.cents)));
    el("data").hidden=false;el("status").textContent="Verbunden";
    try{const h=await fetch("/control/hunter/capabilities",{headers:{Authorization:"Bearer "+token},cache:"no-store",signal:AbortSignal.timeout(7000)});if(!h.ok)throw Error();const c=await h.json();if(current===generation)el("hunter").textContent="Hunter-Katalog: "+c.status+" · "+c.route_count+" Routen (Metadaten)";}catch{if(current===generation)el("hunter").textContent="Hunter-Katalog: nicht erreichbar";}
  }catch(e){if(current!==generation)return;el("data").hidden=true;el("status").textContent="Abfrage fehlgeschlagen: "+e.message;}
  finally{if(current===generation&&token)timer=setTimeout(refresh,15000);}
}
function disconnect(){generation++;token="";clearTimeout(timer);el("token").value="";el("data").hidden=true;el("status").textContent="Nicht verbunden";}
el("connect").addEventListener("click",()=>{const value=el("token").value;disconnect();token=value;if(token)refresh();});
el("disconnect").addEventListener("click",disconnect);
window.addEventListener("pagehide",disconnect);
