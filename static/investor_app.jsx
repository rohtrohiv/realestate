const {useState,useMemo,useRef,useEffect} = React;
const {BarChart,Bar,XAxis,YAxis,Tooltip,ResponsiveContainer,PieChart,Pie,Cell,AreaChart,Area,CartesianGrid,ComposedChart,Line} = Recharts;

const D = window.__FINANCIAL_DATA__;

const C = {
  bg:"#FDFCFA",card:"#FFFFFF",alt:"#F9F8F5",
  border:"#ECEAE5",borderL:"#F3F2EE",
  tx:"#1D1B18",txM:"#6D6A63",txL:"#A8A49D",
  navy:"#273B56",navyL:"#3D587A",
  gold:"#C69214",goldL:"#E3B94A",goldBg:"rgba(198,146,20,0.04)",
  blue:"#4080D0",teal:"#1B8F7E",green:"#2B8E52",
  red:"#CC3D3D",orange:"#D47418",purple:"#7640BF",rose:"#B04070",
  fcBg:"rgba(64,128,208,0.04)",fcBdr:"rgba(64,128,208,0.12)",
};
const PAL=["#273B56","#4080D0","#1B8F7E","#C69214","#D47418","#2B8E52","#7640BF","#B04070","#CC3D3D"];

const f$=n=>{if(n==null)return"–";const a=Math.abs(n),s=n<0?"-":"";if(a>=1e6)return`${s}$${(a/1e6).toFixed(1)}M`;if(a>=1e3)return`${s}$${(a/1e3).toFixed(0)}K`;return`${s}$${a}`;};
const fF=n=>n!=null?`${n<0?"-":""}$${Math.abs(Math.round(n)).toLocaleString()}`:"–";
const fN=n=>n!=null?n.toLocaleString():"–";
const fP=n=>n!=null?`${n}%`:"–";

const Tip=({active,payload,label,fmt})=>{
  if(!active||!payload?.length)return null;
  return(<div style={{background:"#fff",border:`1px solid ${C.border}`,borderRadius:10,padding:"10px 14px",boxShadow:"0 6px 24px rgba(0,0,0,0.05)",fontFamily:"inherit",maxWidth:260}}>
    <div style={{fontSize:10.5,color:C.txL,fontWeight:500,marginBottom:4}}>{label}</div>
    {payload.filter(p=>p.value!==0).map((p,i)=>(<div key={i} style={{display:"flex",justifyContent:"space-between",gap:14,marginTop:2}}>
      <span style={{fontSize:11.5,color:p.color||C.navy}}>{p.name}</span>
      <span style={{fontSize:11.5,fontWeight:600,color:p.color||C.navy}}>{fmt?fmt(p.value,p.name):fF(p.value)}</span>
    </div>))}
  </div>);
};

const Card=({children,title,sub,style:st,noPad})=>(<div style={{background:C.card,border:`1px solid ${C.border}`,borderRadius:14,padding:noPad?0:"22px 24px",overflow:"hidden",...st}}>
  {title&&<div style={{marginBottom:14,...(noPad?{padding:"22px 24px 0"}:{})}}><div style={{fontSize:13.5,fontWeight:650,color:C.navy,letterSpacing:"0.01em"}}>{title}</div>
  {sub&&<div style={{fontSize:11,color:C.txL,marginTop:2}}>{sub}</div>}</div>}{children}</div>);

const Metric=({label,value,sub,accent,small})=>(<div style={{background:accent?C.goldBg:C.card,border:`1px solid ${accent?"rgba(198,146,20,0.12)":C.border}`,borderRadius:14,padding:small?"14px 16px":"18px 20px"}}>
  <div style={{fontSize:9,color:C.txL,textTransform:"uppercase",letterSpacing:"1.5px",fontWeight:600}}>{label}</div>
  <div style={{fontSize:small?20:25,fontWeight:750,color:accent?C.gold:C.navy,marginTop:4,lineHeight:1.1,letterSpacing:"-0.02em"}}>{value}</div>
  {sub&&<div style={{fontSize:11,color:C.txL,marginTop:4,lineHeight:1.35}}>{sub}</div>}</div>);

const Tag=({color,children})=>(<span style={{display:"inline-block",padding:"2px 9px",borderRadius:99,fontSize:10,fontWeight:600,background:color+"14",color,whiteSpace:"nowrap"}}>{children}</span>);

const Insight=({icon,color,children})=>(<div style={{display:"flex",gap:10,padding:"10px 14px",background:color+"08",borderLeft:`3px solid ${color}`,borderRadius:"0 8px 8px 0"}}>
  <span style={{fontSize:13,flexShrink:0}}>{icon}</span>
  <span style={{fontSize:11.5,color:C.tx,lineHeight:1.45}}>{children}</span>
</div>);
const TH=({children,align="left",style:st})=>(<th style={{padding:"9px 10px",textAlign:align,color:C.txL,fontWeight:600,fontSize:9.5,textTransform:"uppercase",letterSpacing:"1.2px",whiteSpace:"nowrap",borderBottom:`2px solid ${C.border}`,background:C.alt,position:"sticky",top:0,zIndex:1,...st}}>{children}</th>);
const TD=({children,style:st,bold,gold})=>(<td style={{padding:"8px 10px",fontSize:12,color:gold?C.gold:bold?C.tx:C.txM,fontWeight:bold||gold?600:400,borderBottom:`1px solid ${C.borderL}`,whiteSpace:"nowrap",...st}}>{children}</td>);

window.App = function App(){
  const[view,setView]=useState({page:"portfolio",propId:null});
  const go=(page,propId=null)=>setView({page,propId});
  const prop=view.propId?D.props.find(p=>p.id===view.propId):null;

  return(<div style={{minHeight:"100vh",background:C.bg,fontFamily:"'DM Sans',system-ui,-apple-system,sans-serif",color:C.tx,WebkitFontSmoothing:"antialiased"}}>
    <link href="https://fonts.googleapis.com/css2?family=DM+Sans:ital,opsz,wght@0,9..40,300;0,9..40,400;0,9..40,500;0,9..40,600;0,9..40,700;0,9..40,800&family=Fraunces:opsz,wght@9..144,500;9..144,700;9..144,800&display=swap" rel="stylesheet"/>
    <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet"/>

    <header style={{background:"#fff",borderBottom:`1px solid ${C.border}`}}>
      <div style={{maxWidth:1400,margin:"0 auto",padding:"0 32px"}}>
        <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",padding:"16px 0",flexWrap:"wrap",gap:12}}>
          <div style={{display:"flex",alignItems:"center",gap:14}}>
            <div style={{width:36,height:36,borderRadius:9,background:`linear-gradient(135deg,${C.goldL},${C.gold})`,display:"flex",alignItems:"center",justifyContent:"center",fontSize:18,fontWeight:800,color:"#fff",fontFamily:"'Fraunces',serif",cursor:"pointer"}} onClick={()=>go("portfolio")}>O</div>
            <div>
              <h1 style={{margin:0,fontSize:17,fontWeight:700,color:C.navy,fontFamily:"'Fraunces',serif",letterSpacing:"-0.01em",cursor:"pointer"}} onClick={()=>go("portfolio")}>Olympus Property Group</h1>
              <div style={{fontSize:10.5,color:C.txL,letterSpacing:"1px",textTransform:"uppercase",marginTop:1}}>Financial Dashboard · 2025 Actuals + 2026 Budget</div>
            </div>
          </div>
          <div style={{display:"flex",alignItems:"center",gap:6,fontSize:12}}>
            <span style={{color:view.page==="portfolio"?C.gold:C.blue,cursor:"pointer",fontWeight:view.page==="portfolio"?600:400}} onClick={()=>go("portfolio")}>Portfolio</span>
            {prop&&<><span style={{color:C.txL}}>›</span><span style={{color:C.gold,fontWeight:600}}>{prop.short}</span></>}
          </div>
        </div>
      </div>
    </header>

    <main style={{maxWidth:1400,margin:"0 auto",padding:"24px 32px 60px"}}>
      {view.page==="portfolio"&&<Portfolio onSelect={id=>go("property",id)}/>}
      {view.page==="property"&&prop&&<Property prop={prop} onBack={()=>go("portfolio")}/>}
    </main>
  </div>);
}

const FIPS={"01":"AL","02":"AK","04":"AZ","05":"AR","06":"CA","08":"CO","09":"CT","10":"DE","11":"DC","12":"FL","13":"GA","15":"HI","16":"ID","17":"IL","18":"IN","19":"IA","20":"KS","21":"KY","22":"LA","23":"ME","24":"MD","25":"MA","26":"MI","27":"MN","28":"MS","29":"MO","30":"MT","31":"NE","32":"NV","33":"NH","34":"NJ","35":"NM","36":"NY","37":"NC","38":"ND","39":"OH","40":"OK","41":"OR","42":"PA","44":"RI","45":"SC","46":"SD","47":"TN","48":"TX","49":"UT","50":"VT","51":"VA","53":"WA","54":"WV","55":"WI","56":"WY"};

const topoFeatures=(topo,objName)=>{
  const obj=topo.objects[objName];
  const tf=topo.transform;const sc=tf.scale,tr=tf.translate;
  const decodeArc=(arcIdx)=>{
    const arc=topo.arcs[arcIdx<0?~arcIdx:arcIdx];
    const coords=[];let x=0,y=0;
    arc.forEach(pt=>{x+=pt[0];y+=pt[1];coords.push([x*sc[0]+tr[0],y*sc[1]+tr[1]]);});
    return arcIdx<0?coords.reverse():coords;
  };
  const decodeRing=(arcs)=>{
    let coords=[];
    arcs.forEach(idx=>{const pts=decodeArc(idx);if(coords.length)pts.shift();coords=coords.concat(pts);});
    return coords;
  };
  return{type:"FeatureCollection",features:obj.geometries.map(g=>{
    let geometry;
    if(g.type==="Polygon") geometry={type:"Polygon",coordinates:g.arcs.map(decodeRing)};
    else if(g.type==="MultiPolygon") geometry={type:"MultiPolygon",coordinates:g.arcs.map(poly=>poly.map(decodeRing))};
    else geometry={type:g.type,coordinates:[]};
    return{type:"Feature",id:g.id,properties:g.properties||{},geometry};
  })};
};

const MAP_METRICS=[
  {id:'noi',label:'NOI',get:p=>p.kpis.noi,fmt:f$,agg:'sum',good:'high'},
  {id:'rev',label:'Revenue',get:p=>p.kpis.rev,fmt:f$,agg:'sum',good:'high'},
  {id:'units',label:'Units',get:p=>p.units,fmt:fN,agg:'sum',good:'high'},
  {id:'noi_margin',label:'NOI Margin',get:p=>p.kpis.noi_margin,fmt:v=>fP(v),agg:'wavg',good:'high'},
  {id:'opex_ratio',label:'Expense Ratio',get:p=>p.kpis.opex_ratio,fmt:v=>fP(v),agg:'wavg',good:'low'},
  {id:'rev_pu',label:'Rev/Unit',get:p=>p.kpis.rev_pu,fmt:fF,agg:'wavg',good:'high'},
  {id:'noi_pu',label:'NOI/Unit',get:p=>p.kpis.noi_pu,fmt:fF,agg:'wavg',good:'high'},
];

function USMap({props,onSelect,metrics}){
  const ref=useRef(null);
  const[ready,setReady]=useState(false);
  const[tipData,setTipData]=useState(null);
  const[tipPos,setTipPos]=useState({x:0,y:0});
  const geoRef=useRef(null);
  const pathRef=useRef(null);

  const mets=metrics.map(id=>MAP_METRICS.find(m=>m.id===id)).filter(Boolean);
  const met=mets[0]||MAP_METRICS[0]; // first selected = color driver

  const stateData=useMemo(()=>{
    const sd={};
    props.forEach(pr=>{
      if(!sd[pr.state]) sd[pr.state]={noi:0,units:0,rev:0,opex:0,props:[],count:0};
      sd[pr.state].noi+=pr.kpis.noi;
      sd[pr.state].units+=pr.units;
      sd[pr.state].rev+=pr.kpis.rev;
      sd[pr.state].opex+=pr.kpis.opex;
      sd[pr.state].props.push(pr);
      sd[pr.state].count++;
    });
    // compute derived metrics per state
    Object.values(sd).forEach(s=>{
      s.noi_margin=s.rev?Math.round(s.noi/s.rev*1000)/10:0;
      s.opex_ratio=s.rev?Math.round(s.opex/s.rev*1000)/10:0;
      s.rev_pu=s.units?Math.round(s.rev/s.units):0;
      s.noi_pu=s.units?Math.round(s.noi/s.units):0;
    });
    return sd;
  },[props]);

  const stateVal=(st)=>{
    const sd=stateData[st];
    if(!sd)return null;
    if(met.agg==='sum') return sd[met.id]||0;
    return sd[met.id]||0;
  };
  const activeVals=Object.keys(stateData).map(st=>stateVal(st)).filter(v=>v!=null);
  const minVal=Math.min(...activeVals);
  const maxVal=Math.max(...activeVals);

  // Initial render - draw shapes
  useEffect(()=>{
    if(!ref.current)return;
    const svg=d3.select(ref.current);
    svg.selectAll("*").remove();
    const w=900,h=580;
    svg.attr("viewBox",`0 0 ${w} ${h}`);

    fetch("https://cdn.jsdelivr.net/npm/us-atlas@3/states-10m.json")
      .then(r=>r.json())
      .then(topo=>{
        const geojson=topoFeatures(topo,"states");
        geoRef.current=geojson;
        const projection=d3.geoAlbersUsa().fitSize([w-60,h-60],geojson);
        const path=d3.geoPath().projection(projection);
        pathRef.current=path;

        svg.selectAll("path.state")
          .data(geojson.features)
          .join("path")
          .attr("class","state")
          .attr("d",path)
          .attr("fill","#eef1f4")
          .attr("stroke","#fff")
          .attr("stroke-width",0.5)
          .style("cursor","default")
          .on("mouseenter",function(ev,d){
            const abbr=FIPS[String(d.id).padStart(2,"0")];
            if(!stateData[abbr])return;
            d3.select(this).attr("stroke",C.gold).attr("stroke-width",2.5);
            const[cx,cy]=path.centroid(d);
            setTipData({abbr,...stateData[abbr]});
            setTipPos({x:cx/w*100,y:cy/h*100});
          })
          .on("mouseleave",function(ev,d){
            const abbr=FIPS[String(d.id).padStart(2,"0")];
            d3.select(this).attr("stroke","#fff").attr("stroke-width",stateData[abbr]?1.5:0.5);
            setTipData(null);
          })
          .on("click",function(ev,d){
            const abbr=FIPS[String(d.id).padStart(2,"0")];
            if(stateData[abbr]&&stateData[abbr].count===1) onSelect(stateData[abbr].props[0].id);
          });

        // Label offsets for states where centroid is awkward
        const LO={"FL":[25,-15],"MI":[10,15],"LA":[0,-5]};
        const lx=(d,dx)=>{const abbr=FIPS[String(d.id).padStart(2,"0")];return path.centroid(d)[0]+(LO[abbr]?.[0]||0)+dx;};
        const ly=(d,dy)=>{const abbr=FIPS[String(d.id).padStart(2,"0")];return path.centroid(d)[1]+(LO[abbr]?.[1]||0)+dy;};

        svg.selectAll("text.label")
          .data(geojson.features.filter(d=>{const abbr=FIPS[String(d.id).padStart(2,"0")];return stateData[abbr];}))
          .join("text")
          .attr("class","label")
          .attr("x",d=>lx(d,0))
          .attr("y",d=>ly(d,-6))
          .attr("text-anchor","middle")
          .attr("dominant-baseline","middle")
          .attr("fill","#fff")
          .attr("font-size",10)
          .attr("font-weight",700)
          .attr("font-family","inherit")
          .attr("paint-order","stroke")
          .attr("stroke",C.navy)
          .attr("stroke-width",3)
          .style("pointer-events","none")
          .text(d=>FIPS[String(d.id).padStart(2,"0")]);

        svg.selectAll("text.val")
          .data(geojson.features.filter(d=>{const abbr=FIPS[String(d.id).padStart(2,"0")];return stateData[abbr];}))
          .join("text")
          .attr("class","val")
          .attr("x",d=>lx(d,0))
          .attr("y",d=>ly(d,8))
          .attr("text-anchor","middle")
          .attr("dominant-baseline","middle")
          .attr("fill","rgba(255,255,255,0.9)")
          .attr("font-size",8)
          .attr("font-weight",600)
          .attr("font-family","'JetBrains Mono',monospace")
          .attr("paint-order","stroke")
          .attr("stroke",C.navy)
          .attr("stroke-width",2.5)
          .style("pointer-events","none")
          .text("");

        setReady(true);
      })
      .catch(()=>setReady(false));
  },[]);

  // Re-color when metric changes
  useEffect(()=>{
    if(!ref.current||!ready)return;
    const svg=d3.select(ref.current);
    const isLowGood=met.good==='low';
    svg.selectAll("path.state")
      .attr("fill",d=>{
        const abbr=FIPS[String(d.id).padStart(2,"0")];
        const v=stateVal(abbr);
        if(v==null)return "#eef1f4";
        const norm=maxVal===minVal?0.5:(v-minVal)/(maxVal-minVal);
        const score=isLowGood?1-norm:norm;
        const intensity=0.2+0.8*score;
        return d3.interpolate("#c7d9e8",C.navy)(intensity);
      })
      .attr("stroke-width",d=>{const abbr=FIPS[String(d.id).padStart(2,"0")];return stateData[abbr]?1.5:0.5;})
      .style("cursor",d=>{const abbr=FIPS[String(d.id).padStart(2,"0")];return stateData[abbr]?"pointer":"default";});

    svg.selectAll("text.val")
      .attr("font-size",mets.length>2?6:mets.length>1?7:8)
      .text(d=>{
        const abbr=FIPS[String(d.id).padStart(2,"0")];
        const sd=stateData[abbr];
        if(!sd)return "";
        return mets.map(m=>{const v=sd[m.id];return v!=null?m.fmt(v):"";}).join(" · ");
      });
  },[metrics.join(","),ready]);

  return(<div style={{position:"relative"}}>
    <svg ref={ref} style={{width:"100%",height:"auto",minHeight:300}}/>
    {!ready&&<div style={{textAlign:"center",padding:40,color:C.txL,fontSize:12}}>Loading map...</div>}
    {tipData&&(<div style={{position:"absolute",left:`${tipPos.x}%`,top:`${tipPos.y-2}%`,transform:"translate(-50%,-100%)",background:"#fff",border:`1px solid ${C.border}`,borderRadius:10,padding:"12px 16px",boxShadow:"0 6px 24px rgba(0,0,0,0.08)",zIndex:10,minWidth:200,pointerEvents:"none"}}>
      <div style={{fontSize:12,fontWeight:700,color:C.navy,marginBottom:6}}>{tipData.abbr} · {tipData.count} {tipData.count===1?"property":"properties"}</div>
      {tipData.props.map((pr,i)=>(<div key={i} style={{fontSize:11,color:C.txM,marginBottom:2}}>{pr.short} · {pr.units} units</div>))}
      <div style={{borderTop:`1px solid ${C.borderL}`,marginTop:6,paddingTop:6,display:"flex",gap:12,flexWrap:"wrap"}}>
        {MAP_METRICS.slice(0,5).map(m=>{
          const v=tipData[m.id];
          const isActive=metrics.includes(m.id);
          return(<div key={m.id}><div style={{fontSize:8,color:isActive?C.gold:C.txL,textTransform:"uppercase",fontWeight:600}}>{m.label}</div>
            <div style={{fontSize:isActive?14:12,fontWeight:isActive?750:600,color:isActive?C.navy:C.txM}}>{v!=null?m.fmt(v):"–"}</div></div>);
        })}
      </div>
    </div>)}
    <div style={{display:"flex",justifyContent:"center",alignItems:"center",gap:16,marginTop:4}}>
      <span style={{fontSize:10,color:C.txL}}>Color: {met.label}</span>
      <div style={{display:"flex",alignItems:"center",gap:0}}>
        {[0,0.2,0.4,0.6,0.8,1.0].map((t,i)=>(<div key={i} style={{width:22,height:10,background:d3.interpolate("#c7d9e8",C.navy)(t),borderRadius:i===0?"3px 0 0 3px":i===5?"0 3px 3px 0":"0"}}/>))}
      </div>
      <span style={{fontSize:9,color:C.txL}}>{met.good==='low'?"High → Low":"Low → High"}</span>
      {mets.length>1&&<span style={{fontSize:9,color:C.txL}}>· Showing {mets.length} metrics</span>}
    </div>
  </div>);
}

function Portfolio({onSelect}){
  const p=D.portfolio;
  const props=D.props;
  const[sortKpi,setSortKpi]=useState("noi");
  const[tblCol,setTblCol]=useState("noi");
  const[insightsOpen,setInsightsOpen]=useState(false);
  const[tblDir,setTblDir]=useState("desc");
  const[mapMetrics,setMapMetrics]=useState(["noi"]);
  const doTblSort=col=>{if(tblCol===col)setTblDir(d=>d==="desc"?"asc":"desc");else{setTblCol(col);setTblDir("desc");}};

  const tblCols=[
    {id:"name",label:"Property",get:p=>p.name,type:"str"},
    {id:"units",label:"Units",get:p=>p.units},
    {id:"rev",label:"Revenue",get:p=>p.kpis.rev,good:"high"},
    {id:"opex",label:"OpEx",get:p=>p.kpis.opex,good:"low"},
    {id:"noi",label:"NOI",get:p=>p.kpis.noi,good:"high"},
    {id:"noi_margin",label:"Margin",get:p=>p.kpis.noi_margin,good:"high"},
    {id:"interest",label:"Interest",get:p=>p.kpis.interest,good:"low"},
    {id:"capex",label:"CapEx",get:p=>p.kpis.capex,good:"low"},
    {id:"ni",label:"Net Income",get:p=>p.kpis.ni,good:"high"},
    {id:"ancf",label:"Adj NCF",get:p=>p.kpis.ancf,good:"high"},
    {id:"rev_pu",label:"Rev/Unit",get:p=>p.kpis.rev_pu,good:"high"},
    {id:"noi_pu",label:"NOI/Unit",get:p=>p.kpis.noi_pu,good:"high"},
  ];

  const tableSorted=useMemo(()=>{
    const col=tblCols.find(c=>c.id===tblCol)||tblCols[4];
    const s=[...props].sort((a,b)=>{
      const av=col.get(a),bv=col.get(b);
      if(col.type==="str")return tblDir==="asc"?String(av).localeCompare(String(bv)):String(bv).localeCompare(String(av));
      return tblDir==="desc"?bv-av:av-bv;
    });
    return s;
  },[tblCol,tblDir]);

  const KPI_OPTS=[
    {id:"noi",label:"NOI",get:k=>k.noi,fmt:f$},
    {id:"noi_margin",label:"NOI Margin",get:k=>k.noi_margin,fmt:v=>fP(v)},
    {id:"rev",label:"Revenue",get:k=>k.rev,fmt:f$},
    {id:"ni",label:"Net Income",get:k=>k.ni,fmt:f$},
    {id:"ancf",label:"Adj NCF",get:k=>k.ancf,fmt:f$},
    {id:"rev_pu",label:"Rev/Unit",get:k=>k.rev_pu,fmt:fF},
    {id:"noi_pu",label:"NOI/Unit",get:k=>k.noi_pu,fmt:fF},
    {id:"opex_ratio",label:"Expense Ratio",get:k=>k.opex_ratio,fmt:v=>fP(v),invert:true},
  ];
  const activeKpi=KPI_OPTS.find(o=>o.id===sortKpi)||KPI_OPTS[0];
  const sorted=useMemo(()=>{
    const s=[...props].sort((a,b)=>activeKpi.get(b.kpis)-activeKpi.get(a.kpis));
    return activeKpi.invert?s.reverse():s;
  },[sortKpi]);
  const top3=sorted.slice(0,3);
  const bot3=sorted.slice(-3).reverse();

  return(<div style={{display:"flex",flexDirection:"column",gap:18}}>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(190px,1fr))",gap:14}}>
      <Metric label="Portfolio Revenue" value={f$(p.total_rev)} sub={`${p.properties} properties · ${fN(p.total_units)} units`} accent/>
      <Metric label="Net Operating Income" value={f$(p.total_noi)} sub={`${fP(p.noi_margin)} portfolio NOI margin`}/>
      <Metric label="Operating Expenses" value={f$(p.total_opex)} sub={`${fP(Math.round(p.total_opex/p.total_rev*100))} expense ratio`}/>
      <Metric label="Net Income" value={f$(p.total_ni)} sub={`Adj NCF: ${f$(p.total_ancf)}`}/>
    </div>

    {/* Portfolio Insights */}
    {(()=>{
      const insights=[];
      // Budget vs Actual
      const bgt=p.budget;
      if(bgt){
        const noiVar=Math.round((bgt.noi-p.total_noi)/p.total_noi*100);
        if(noiVar<-3) insights.push({icon:"📉",color:C.red,text:`2026 budget projects NOI declining ${Math.abs(noiVar)}% to ${f$(bgt.noi)}, driven by expense growth outpacing revenue.`});
        else if(noiVar>3) insights.push({icon:"📈",color:C.green,text:`2026 budget projects NOI growth of ${noiVar}% to ${f$(bgt.noi)}.`});
        else insights.push({icon:"📊",color:C.blue,text:`2026 budget holds NOI roughly flat at ${f$(bgt.noi)} (${noiVar>=0?"+":""}${noiVar}% vs 2025 actual).`});
      }
      // Highest vacancy property
      const highVac=[...props].sort((a,b)=>b.kpis.vac_pct-a.kpis.vac_pct)[0];
      if(highVac.kpis.vac_pct>6) insights.push({icon:"🏚️",color:C.orange,text:`${highVac.short} has the highest vacancy at ${fP(highVac.kpis.vac_pct)}, contributing ${f$(Math.abs(highVac.kpis.adj))} in total adjustments.`});
      // Margin spread
      const margins=props.map(p=>p.kpis.noi_margin).sort((a,b)=>a-b);
      const spread=margins[margins.length-1]-margins[0];
      if(spread>20) insights.push({icon:"⚖️",color:C.purple,text:`NOI margin ranges from ${fP(margins[0])} to ${fP(margins[margins.length-1])} — a ${Math.round(spread)} point spread across the portfolio, indicating significant operational variation.`});
      // Best YoY improver
      const withYoy=props.filter(p=>p.kpis.noi_yoy!=null);
      if(withYoy.length){
        const best=[...withYoy].sort((a,b)=>(b.kpis.noi_yoy||0)-(a.kpis.noi_yoy||0))[0];
        const worst=[...withYoy].sort((a,b)=>(a.kpis.noi_yoy||0)-(b.kpis.noi_yoy||0))[0];
        if(worst.kpis.noi_yoy<-3) insights.push({icon:"⚠️",color:C.red,text:`${worst.short} saw the largest NOI decline year-over-year at ${worst.kpis.noi_yoy}%, worth monitoring for potential operational issues.`});
      }
      // Largest property concentration
      const biggest=sorted[0];
      const bigPct=Math.round(biggest.kpis.noi/p.total_noi*100);
      if(bigPct>25) insights.push({icon:"🏢",color:C.navy,text:`${biggest.short} generates ${bigPct}% of portfolio NOI (${f$(biggest.kpis.noi)}), making it the most significant asset in the portfolio.`});

      return insights.length>0?(<div style={{background:C.card,border:`1px solid ${C.border}`,borderRadius:14,overflow:"hidden"}}>
        <div onClick={()=>setInsightsOpen(!insightsOpen)} style={{display:"flex",justifyContent:"space-between",alignItems:"center",padding:"14px 20px",cursor:"pointer",userSelect:"none"}}
          onMouseEnter={e=>e.currentTarget.style.background=C.alt} onMouseLeave={e=>e.currentTarget.style.background="transparent"}>
          <div><div style={{fontSize:13.5,fontWeight:650,color:C.navy,letterSpacing:"0.01em"}}>Key Insights</div>
            <div style={{fontSize:11,color:C.txL,marginTop:2}}>Auto-generated from portfolio data · {insights.length} insight{insights.length>1?"s":""}</div></div>
          <span style={{fontSize:16,color:C.txL,transition:"transform .2s",transform:insightsOpen?"rotate(180deg)":"rotate(0deg)"}}>▾</span>
        </div>
        {insightsOpen&&<div style={{padding:"0 20px 16px",display:"flex",flexDirection:"column",gap:8}}>{insights.map((ins,i)=><Insight key={i} icon={ins.icon} color={ins.color}>{ins.text}</Insight>)}</div>}
      </div>):null;
    })()}

    {/* KPI toggle */}
    <div style={{display:"flex",alignItems:"center",gap:10,flexWrap:"wrap"}}>
      <span style={{fontSize:12,fontWeight:600,color:C.navy}}>Rank by:</span>
      {KPI_OPTS.map(opt=>(
        <button key={opt.id} onClick={()=>setSortKpi(opt.id)} style={{
          padding:"6px 14px",fontSize:11.5,fontWeight:sortKpi===opt.id?650:450,
          background:sortKpi===opt.id?C.navy:C.card,
          color:sortKpi===opt.id?"#fff":C.txM,
          border:`1px solid ${sortKpi===opt.id?C.navy:C.border}`,
          borderRadius:8,cursor:"pointer",fontFamily:"inherit",transition:"all .15s",
        }}>{opt.label}</button>
      ))}
    </div>

    {/* Top 3 & Bottom 3 */}
    {[{label:"Top Performers",items:top3,icon:"▲",color:C.green},
      {label:"Bottom Performers",items:bot3,icon:"▼",color:C.orange}].map(group=>(
      <div key={group.label}>
        <div style={{display:"flex",alignItems:"center",gap:6,marginBottom:10}}>
          <span style={{fontSize:12,color:group.color,fontWeight:700}}>{group.icon}</span>
          <span style={{fontSize:13,fontWeight:650,color:C.navy,letterSpacing:"0.02em"}}>{group.label}</span>
          <span style={{fontSize:11,color:C.txL}}>by {activeKpi.label}</span>
        </div>
        <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fill,minmax(340px,1fr))",gap:14}}>
          {group.items.map((prop,rank)=>{
            const k=prop.kpis;
            const i=props.indexOf(prop);
            const maxVal=Math.max(...props.map(p=>Math.abs(activeKpi.get(p.kpis))));
            const kpiVal=activeKpi.get(k);
            const rankColors=group.color===C.green?[C.green,'#4caf50','#81c784']:[C.red,C.orange,'#e8a838'];
            const rc=rankColors[rank]||rankColors[2];
            return(<div key={prop.id} onClick={()=>onSelect(prop.id)} style={{background:C.card,border:`1px solid ${C.border}`,borderRadius:14,padding:"20px 22px",cursor:"pointer",transition:"all .2s",borderLeft:`4px solid ${rc}`}}
              onMouseEnter={e=>{e.currentTarget.style.boxShadow="0 4px 20px rgba(0,0,0,0.06)";e.currentTarget.style.borderColor=rc}}
              onMouseLeave={e=>{e.currentTarget.style.boxShadow="none";e.currentTarget.style.borderColor=C.border}}>
              <div style={{display:"flex",justifyContent:"space-between",alignItems:"flex-start",marginBottom:10}}>
                <div>
                  <div style={{fontSize:14,fontWeight:700,color:C.navy}}>{prop.name}</div>
                  <div style={{fontSize:10.5,color:C.txL,marginTop:1}}>{prop.city}, {prop.state} · {prop.units} units</div>
                </div>
                <div style={{fontSize:10.5,color:C.blue,fontWeight:500}}>View →</div>
              </div>
              <div style={{display:"grid",gridTemplateColumns:"1fr 1fr 1fr",gap:8,marginBottom:12}}>
                <div><div style={{fontSize:8.5,color:C.txL,textTransform:"uppercase",letterSpacing:"1px",fontWeight:600}}>Revenue</div>
                  <div style={{fontSize:16,fontWeight:700,color:C.navy,marginTop:2}}>{f$(k.rev)}</div></div>
                <div><div style={{fontSize:8.5,color:C.txL,textTransform:"uppercase",letterSpacing:"1px",fontWeight:600}}>NOI</div>
                  <div style={{fontSize:16,fontWeight:700,color:rc,marginTop:2}}>{f$(k.noi)}</div></div>
                <div><div style={{fontSize:8.5,color:C.txL,textTransform:"uppercase",letterSpacing:"1px",fontWeight:600}}>{activeKpi.id==="noi"||activeKpi.id==="rev"||activeKpi.id==="noi_margin"?"Margin":activeKpi.label}</div>
                  <div style={{fontSize:16,fontWeight:700,color:activeKpi.id==="noi"||activeKpi.id==="rev"?(k.noi_margin>=60?C.green:k.noi_margin>=50?C.txM:C.orange):rc,marginTop:2}}>{activeKpi.id==="noi"||activeKpi.id==="rev"||activeKpi.id==="noi_margin"?fP(k.noi_margin):activeKpi.fmt(kpiVal)}</div></div>
              </div>
              <div style={{height:3,borderRadius:2,background:C.borderL}}>
                <div style={{height:"100%",borderRadius:2,background:rc,width:`${Math.abs(kpiVal)/maxVal*100}%`,opacity:0.5}}/></div>
            </div>);
          })}
        </div>
      </div>
    ))}

    <Card title="Property Comparison" sub="Click any column to sort" noPad>
      <div style={{overflowX:"auto",padding:"0 0 8px"}}>
        <table style={{width:"100%",borderCollapse:"collapse",minWidth:1100}}>
          <thead><tr>
            {tblCols.map(col=>(<th key={col.id} onClick={()=>doTblSort(col.id)} style={{padding:"9px 10px",textAlign:col.id==="name"?"left":"right",color:tblCol===col.id?C.navy:C.txL,fontWeight:tblCol===col.id?700:600,fontSize:9.5,textTransform:"uppercase",letterSpacing:"1.2px",whiteSpace:"nowrap",borderBottom:`2px solid ${tblCol===col.id?C.gold:C.border}`,background:tblCol===col.id?C.goldBg:C.alt,position:"sticky",top:0,zIndex:1,cursor:"pointer",userSelect:"none",transition:"all .15s"}}>{col.label}{tblCol===col.id?(tblDir==="desc"?" ↓":" ↑"):""}</th>))}
          </tr></thead>
          <tbody>
            {tableSorted.map((prop,i)=>{const k=prop.kpis;const pi=props.indexOf(prop);return(<tr key={i} onClick={()=>onSelect(prop.id)} style={{cursor:"pointer",transition:"background .15s"}} onMouseEnter={e=>e.currentTarget.style.background=C.alt} onMouseLeave={e=>e.currentTarget.style.background="transparent"}>
              <TD bold><span style={{borderLeft:`3px solid ${PAL[pi%PAL.length]}`,paddingLeft:8}}>{prop.name}</span></TD>
              <TD>{prop.units}</TD>
              <TD style={{textAlign:"right"}}>{fF(k.rev)}</TD>
              <TD style={{textAlign:"right"}}>{fF(k.opex)}</TD>
              <TD gold style={{textAlign:"right"}}>{fF(k.noi)}</TD>
              <TD style={{textAlign:"right"}}><Tag color={k.noi_margin>=60?C.green:k.noi_margin>=50?C.navy:C.orange}>{fP(k.noi_margin)}</Tag></TD>
              <TD style={{textAlign:"right"}}>{fF(k.interest)}</TD>
              <TD style={{textAlign:"right"}}>{fF(k.capex)}</TD>
              <TD style={{textAlign:"right",fontWeight:600,color:k.ni>=0?C.navy:C.red}}>{fF(k.ni)}</TD>
              <TD style={{textAlign:"right",fontWeight:600,color:k.ancf!==k.ni?C.gold:k.ancf>=0?C.navy:C.red}}>{fF(k.ancf)}</TD>
              <TD style={{textAlign:"right"}}>{fF(k.rev_pu)}</TD>
              <TD style={{textAlign:"right"}}>{fF(k.noi_pu)}</TD>
            </tr>);})}
            <tr style={{background:C.alt}}>
              <TD bold>Portfolio Total</TD><TD bold>{p.total_units}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(p.total_rev)}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(p.total_opex)}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(p.total_noi)}</TD>
              <TD bold style={{textAlign:"right"}}>{fP(p.noi_margin)}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(props.reduce((s,pr)=>s+pr.kpis.interest,0))}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(props.reduce((s,pr)=>s+pr.kpis.capex,0))}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(p.total_ni)}</TD>
              <TD bold style={{textAlign:"right",color:C.gold}}>{fF(p.total_ancf)}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(Math.round(p.total_rev/p.total_units))}</TD>
              <TD bold style={{textAlign:"right"}}>{fF(Math.round(p.total_noi/p.total_units))}</TD>
            </tr>
          </tbody>
        </table>
      </div>
    </Card>

    {/* US Choropleth Map */}
    <Card title="Geographic Distribution" sub={`Active portfolio by state · Hover for detail`}>
      <div style={{display:"flex",gap:5,marginBottom:12,flexWrap:"wrap"}}>
        {MAP_METRICS.map(m=>{const sel=mapMetrics.includes(m.id);return(<button key={m.id} onClick={()=>setMapMetrics(prev=>sel?prev.length>1?prev.filter(x=>x!==m.id):prev:[...prev,m.id])} style={{padding:"5px 12px",fontSize:10.5,fontWeight:sel?650:400,background:sel?C.navy:"transparent",color:sel?"#fff":C.txM,border:`1px solid ${sel?C.navy:C.border}`,borderRadius:7,cursor:"pointer",fontFamily:"inherit",transition:"all .15s"}}>{m.label}</button>);})}
      </div>
      <USMap props={props} onSelect={onSelect} metrics={mapMetrics}/>
    </Card>
  </div>);
}

function Property({prop,onBack}){
  const[tab,setTab]=useState("summary");
  const k=prop.kpis;
  const pi=D.props.findIndex(p=>p.id===prop.id);
  const pc=PAL[pi%PAL.length];
  const tabs=[{id:"summary",l:"Summary"},{id:"revenue",l:"Revenue"},{id:"expenses",l:"Expenses"},{id:"statement",l:"Income Statement"},{id:"annual",l:"Annual Trend"},{id:"budget",l:"2026 Budget"}];

  return(<div style={{display:"flex",flexDirection:"column",gap:18}}>
    <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",flexWrap:"wrap",gap:10}}>
      <div style={{display:"flex",alignItems:"center",gap:12}}>
        <button onClick={onBack} style={{padding:"6px 12px",fontSize:12,background:C.card,border:`1px solid ${C.border}`,borderRadius:8,cursor:"pointer",fontFamily:"inherit",color:C.txM}}>← Portfolio</button>
        <div>
          <div style={{fontSize:18,fontWeight:700,color:C.navy,fontFamily:"'Fraunces',serif"}}>{prop.name}</div>
          <div style={{fontSize:11,color:C.txL,marginTop:1}}>{prop.city}, {prop.state} · {prop.units} units · {prop.sqft} SF · {prop.period}</div>
        </div>
      </div>
    </div>

    <nav style={{display:"flex",gap:0,borderBottom:`1px solid ${C.border}`}}>
      {tabs.map(t=>(<button key={t.id} onClick={()=>setTab(t.id)} style={{padding:"10px 20px",fontSize:12.5,fontWeight:tab===t.id?650:450,color:tab===t.id?C.navy:C.txL,background:"transparent",border:"none",borderBottom:tab===t.id?`2.5px solid ${pc}`:"2.5px solid transparent",cursor:"pointer",fontFamily:"inherit"}}>{t.l}</button>))}
    </nav>

    {tab==="summary"&&<PropSummary prop={prop} pc={pc}/>}
    {tab==="revenue"&&<PropRevenue prop={prop} pc={pc}/>}
    {tab==="expenses"&&<PropExpenses prop={prop} pc={pc}/>}
    {tab==="statement"&&<PropStatement prop={prop} pc={pc}/>}
    {tab==="annual"&&prop.yoy&&<PropAnnual prop={prop} pc={pc}/>}
    {tab==="budget"&&prop.budget&&<PropBudget prop={prop} pc={pc}/>}
  </div>);
}

function PropSummary({prop,pc}){
  const k=prop.kpis;
  const[insightsOpen,setInsightsOpen]=useState(false);
  return(<div style={{display:"flex",flexDirection:"column",gap:16}}>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(170px,1fr))",gap:14}}>
      <Metric label="Revenue" value={f$(k.rev)} sub={`${fF(k.rev_pu)}/unit`} accent small/>
      <Metric label="NOI" value={f$(k.noi)} sub={`${fP(k.noi_margin)} margin · ${fF(k.noi_pu)}/unit`} small/>
      <Metric label="OpEx" value={f$(k.opex)} sub={`${fP(k.opex_ratio)} ratio · ${fF(k.opex_pu)}/unit`} small/>
      <Metric label="Cash Flow" value={f$(k.ocf)} sub={`After ${f$(k.interest)} interest`} small/>
      <Metric label="Net Income" value={f$(k.ni)} sub={k.mpr?`Less ${f$(k.mpr)} principal → ${f$(k.ancf)} adj. NCF`:`After ${f$(k.capex)} CapEx`} small/>
    </div>

    {/* Property Insights */}
    {(()=>{
      const insights=[];
      const portAvg={rev:Math.round(D.portfolio.total_rev/D.portfolio.total_units),opex:Math.round(D.portfolio.total_opex/D.portfolio.total_units),noi:Math.round(D.portfolio.total_noi/D.portfolio.total_units),margin:D.portfolio.noi_margin};
      const mo=prop.chart;

      // NOI margin vs portfolio
      if(k.noi_margin>portAvg.margin+8) insights.push({icon:"🏆",color:C.green,text:`NOI margin of ${fP(k.noi_margin)} is ${Math.round(k.noi_margin-portAvg.margin)} points above portfolio average (${fP(portAvg.margin)}), making this one of the most efficient properties.`});
      else if(k.noi_margin<portAvg.margin-8) insights.push({icon:"⚠️",color:C.orange,text:`NOI margin of ${fP(k.noi_margin)} trails the portfolio average by ${Math.round(portAvg.margin-k.noi_margin)} points (${fP(portAvg.margin)}), suggesting room for operational improvement.`});

      // Revenue trend (H1 vs H2)
      const h1Rev=mo.slice(0,6).reduce((s,m)=>s+m.rev,0);
      const h2Rev=mo.slice(6,12).reduce((s,m)=>s+m.rev,0);
      const revTrend=h1Rev?Math.round((h2Rev-h1Rev)/h1Rev*100):0;
      if(revTrend<-3) insights.push({icon:"📉",color:C.red,text:`Revenue declined ${Math.abs(revTrend)}% from H1 to H2 (${f$(h1Rev)} → ${f$(h2Rev)}), indicating softening demand or increased concessions in the second half.`});
      else if(revTrend>3) insights.push({icon:"📈",color:C.green,text:`Revenue grew ${revTrend}% from H1 to H2 (${f$(h1Rev)} → ${f$(h2Rev)}), showing strengthening performance.`});

      // Vacancy concern
      if(k.vac_pct>7) insights.push({icon:"🏚️",color:C.red,text:`Vacancy of ${fP(k.vac_pct)} is elevated. ${f$(Math.abs(k.adj))} in total adjustments is reducing effective revenue significantly.`});
      else if(k.vac_pct<3) insights.push({icon:"✅",color:C.green,text:`Vacancy of just ${fP(k.vac_pct)} indicates strong occupancy and demand at this property.`});

      // Budget comparison
      const bgt=prop.budget;
      if(bgt){
        const bNoiVar=Math.round((bgt.kpis.noi-k.noi)/k.noi*100);
        if(bNoiVar<-5) insights.push({icon:"📋",color:C.orange,text:`2026 budget projects NOI declining ${Math.abs(bNoiVar)}% to ${f$(bgt.kpis.noi)}, primarily from ${bgt.kpis.opex>k.opex?"rising expenses":"revenue pressure"}.`});
      }

      // Interest burden
      const intPct=k.noi?Math.round(k.interest/k.noi*100):0;
      if(intPct>65) insights.push({icon:"💰",color:C.orange,text:`Interest consumes ${intPct}% of NOI (${f$(k.interest)}), leaving limited cash flow after debt service.`});

      // OpEx per unit vs portfolio
      if(k.opex_pu>portAvg.opex*1.2) insights.push({icon:"🔧",color:C.red,text:`OpEx of ${fF(k.opex_pu)}/unit is ${Math.round((k.opex_pu-portAvg.opex)/portAvg.opex*100)}% above portfolio average (${fF(portAvg.opex)}/unit). Controllable expenses may need review.`});

      // Concession load
      const ad=prop.adj_detail;
      if(ad){
        const concTotal=Math.abs(ad.concessions?.total||0);
        const concPct=k.rev?Math.round(concTotal/k.rev*1000)/10:0;
        if(concPct>3) insights.push({icon:"🏷️",color:C.orange,text:`Concessions total ${f$(concTotal)} (${concPct}% of revenue), suggesting pricing pressure or aggressive leasing incentives.`});
      }

      return insights.length>0?(<div style={{background:C.card,border:`1px solid ${C.border}`,borderRadius:14,overflow:"hidden"}}>
        <div onClick={()=>setInsightsOpen(!insightsOpen)} style={{display:"flex",justifyContent:"space-between",alignItems:"center",padding:"14px 20px",cursor:"pointer",userSelect:"none"}}
          onMouseEnter={e=>e.currentTarget.style.background=C.alt} onMouseLeave={e=>e.currentTarget.style.background="transparent"}>
          <div><div style={{fontSize:13.5,fontWeight:650,color:C.navy,letterSpacing:"0.01em"}}>Key Insights</div>
            <div style={{fontSize:11,color:C.txL,marginTop:2}}>{insights.length} insight{insights.length>1?"s":""} generated from property data</div></div>
          <span style={{fontSize:16,color:C.txL,transition:"transform .2s",transform:insightsOpen?"rotate(180deg)":"rotate(0deg)"}}>▾</span>
        </div>
        {insightsOpen&&<div style={{padding:"0 20px 16px",display:"flex",flexDirection:"column",gap:8}}>{insights.map((ins,i)=><Insight key={i} icon={ins.icon} color={ins.color}>{ins.text}</Insight>)}</div>}
      </div>):null;
    })()}
    <div style={{display:"grid",gridTemplateColumns:"5fr 3fr",gap:16}}>
      <Card title="Monthly Revenue vs NOI" sub="Jan–Dec 2025">
        <ResponsiveContainer width="100%" height={270}>
          <ComposedChart data={prop.chart} margin={{top:10,right:16,left:16,bottom:4}}>
            <defs><linearGradient id={`g_${prop.id}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={pc} stopOpacity={0.08}/><stop offset="100%" stopColor={pc} stopOpacity={0.01}/></linearGradient></defs>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={f$}/>
            <Tooltip content={<Tip fmt={fF}/>}/>
            <Area type="monotone" dataKey="rev" stroke={pc} fill={`url(#g_${prop.id})`} strokeWidth={2.5} name="Revenue" dot={false}/>
            <Line type="monotone" dataKey="noi" stroke={C.green} strokeWidth={2.5} name="NOI" dot={{fill:C.green,r:3,strokeWidth:0}}/>
            <Line type="monotone" dataKey="opex" stroke={C.red} strokeWidth={1.5} strokeDasharray="4 3" name="OpEx" dot={false}/>
          </ComposedChart>
        </ResponsiveContainer>
      </Card>
      <Card title="Per-Unit Metrics" sub="vs portfolio average">
        {(()=>{
          const portAvg={rev:Math.round(D.portfolio.total_rev/D.portfolio.total_units),opex:Math.round(D.portfolio.total_opex/D.portfolio.total_units),noi:Math.round(D.portfolio.total_noi/D.portfolio.total_units)};
          const metrics=[
            {label:'Rev / Unit',val:k.rev_pu,avg:portAvg.rev,color:pc},
            {label:'OpEx / Unit',val:k.opex_pu,avg:portAvg.opex,color:C.red},
            {label:'NOI / Unit',val:k.noi_pu,avg:portAvg.noi,color:C.green},
          ];
          const mx=Math.max(...metrics.map(m=>Math.max(m.val,m.avg)));
          return(<div style={{display:"flex",flexDirection:"column",gap:16,marginTop:4}}>
            {metrics.map((m,i)=>{
              const diff=m.val-m.avg;const diffPct=m.avg?Math.round(diff/m.avg*100):0;
              return(<div key={i}>
                <div style={{display:"flex",justifyContent:"space-between",marginBottom:5}}>
                  <span style={{fontSize:11.5,fontWeight:600,color:C.navy}}>{m.label}</span>
                  <span style={{fontSize:14,fontWeight:700,color:m.color,fontFamily:"'JetBrains Mono',monospace"}}>{fF(m.val)}</span>
                </div>
                <div style={{position:"relative",height:18,background:C.alt,borderRadius:4,overflow:"hidden"}}>
                  <div style={{height:"100%",width:`${m.val/mx*100}%`,background:m.color,borderRadius:4,opacity:0.7}}/>
                  <div style={{position:"absolute",top:0,left:`${m.avg/mx*100}%`,width:2,height:"100%",background:C.navy,opacity:0.5}}/>
                </div>
                <div style={{display:"flex",justifyContent:"space-between",marginTop:3}}>
                  <span style={{fontSize:10,color:C.txL}}>Portfolio avg: {fF(m.avg)}</span>
                  <span style={{fontSize:10,fontWeight:600,color:diff>=0?C.green:C.red}}>{diff>=0?"+":""}{fF(diff)} ({diffPct>=0?"+":""}{diffPct}%)</span>
                </div>
              </div>);
            })}
          </div>);
        })()}
      </Card>
    </div>
    <div style={{display:"grid",gridTemplateColumns:"1fr 1fr",gap:16}}>
      <Card title="P&L Waterfall" sub="As a % of revenue">
        {(()=>{
          const rv=k.rev;
          const w=[{n:'Revenue',v:k.rev,c:pc},{n:'OpEx',v:-k.opex,c:C.red},{n:'NOI',v:k.noi,c:C.green},{n:'Interest',v:-k.interest,c:C.orange},{n:'Partnership',v:-(k.ocf-k.ni-k.capex),c:C.purple},{n:'CapEx',v:-k.capex,c:C.rose},{n:'Net Income',v:k.ni,c:C.teal}];
          if(k.mpr)w.push({n:'Mortgage Principal',v:-k.mpr,c:C.orange});
          if(k.ancf!==k.ni)w.push({n:'Adj Net Cash Flow',v:k.ancf,c:C.gold});
          const mx=Math.max(...w.map(i=>Math.abs(i.v)));
          return(<div style={{display:"flex",flexDirection:"column",gap:8}}>
            {w.map((item,i)=>{const isT=item.n==='NOI'||item.n==='Net Income'||item.n==='Revenue'||item.n==='Adj Net Cash Flow';
              const pct=rv?Math.round(Math.abs(item.v)/rv*100):0;
              return(<div key={i} style={{display:"flex",alignItems:"center",gap:10}}>
                <div style={{width:95,textAlign:"right",fontSize:11,fontWeight:isT?650:400,color:isT?C.navy:C.txM}}>{item.n}</div>
                <div style={{flex:1,height:20,background:C.alt,borderRadius:4,overflow:"hidden"}}>
                  <div style={{height:"100%",width:`${Math.abs(item.v)/mx*100}%`,background:item.c,borderRadius:4,opacity:isT?0.85:0.6}}/></div>
                <div style={{width:70,textAlign:"right",fontSize:11.5,fontWeight:isT?650:500,color:item.v<0?C.red:C.navy,fontFamily:"'JetBrains Mono',monospace"}}>{f$(item.v)}</div>
                <div style={{width:38,textAlign:"right",fontSize:10,fontWeight:isT?600:400,color:C.txL}}>{item.n==='Revenue'?'':pct+'%'}</div>
              </div>);})}
          </div>);
        })()}
      </Card>
      <Card title="Monthly Per Unit" sub="Revenue and NOI per unit">
        <ResponsiveContainer width="100%" height={230}>
          <ComposedChart data={prop.pu} margin={{top:10,right:16,left:16,bottom:4}}>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={v=>`$${v}`}/>
            <Tooltip content={<Tip fmt={v=>`$${fN(v)}`}/>}/>
            <Bar dataKey="rev" fill={pc} radius={[3,3,0,0]} name="Rev/Unit" barSize={14} opacity={0.75}/>
            <Line type="monotone" dataKey="noi" stroke={C.green} strokeWidth={2.5} name="NOI/Unit" dot={{fill:C.green,r:3,strokeWidth:0}}/>
          </ComposedChart>
        </ResponsiveContainer>
      </Card>
    </div>
  </div>);
}

function round(n){return Math.round(n);}

function PropRevenue({prop,pc}){
  const k=prop.kpis;
  const mo=prop.chart;
  const units=prop.units;
  const[adjCat,setAdjCat]=useState("all");
  // Compute annual totals from monthly
  const sum=key=>mo.reduce((s,m)=>s+(m[key]||0),0);
  const gpr=sum('gpr'),rental=sum('rental'),other=sum('other'),comm=sum('comm');
  const totalAdj=sum('vac'); // vacancy is the main adjustment we have monthly
  const collectionRate=gpr?Math.round(rental/gpr*1000)/10:0;
  const ancillary=other+comm;
  const ancPct=k.rev?Math.round(ancillary/k.rev*1000)/10:0;

  // Revenue per unit monthly
  const rpuData=mo.map(m=>({mo:m.mo,rev:Math.round(m.rev/units),gpr:Math.round(m.gpr/units),rental:Math.round(m.rental/units)}));

  // Gross-to-net waterfall
  const g2n=[
    {n:'Gross Potential Rent',v:gpr,c:pc},
    {n:'Adjustments',v:k.adj,c:C.red},
    {n:'Net Rental Income',v:rental,c:C.green},
    {n:'Other Income',v:other,c:C.blue},
  ];
  if(comm>0) g2n.push({n:'Commercial Income',v:comm,c:C.gold});
  g2n.push({n:'Total Revenue',v:k.rev,c:C.navy});

  // Budget comparison
  const bgt=prop.budget;
  const bRev=bgt?.kpis?.rev;

  return(<div style={{display:"flex",flexDirection:"column",gap:16}}>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(155px,1fr))",gap:14}}>
      <Metric label="Total Revenue" value={f$(k.rev)} sub={`${fF(k.rev_pu)}/unit`} accent small/>
      <Metric label="Gross Potential Rent" value={f$(gpr)} sub={`${fF(Math.round(gpr/units))}/unit`} small/>
      <Metric label="Collection Rate" value={fP(collectionRate)} sub={`${f$(Math.abs(k.adj))} lost to adj.`} small/>
      <Metric label="Physical Vacancy" value={fP(k.vac_pct)} sub={`${f$(Math.abs(totalAdj))} vacancy loss`} small/>
      <Metric label="Ancillary Income" value={f$(ancillary)} sub={`${ancPct}% of total revenue`} small/>
      {bRev&&<Metric label="2026 Budget" value={f$(bRev)} sub={`${bRev>=k.rev?"+":""}${((bRev-k.rev)/k.rev*100).toFixed(1)}% vs actual`} small/>}
    </div>

    <div style={{display:"grid",gridTemplateColumns:"5fr 3fr",gap:16}}>
      <Card title="Monthly Revenue Trend" sub="Total revenue with per-unit overlay">
        <ResponsiveContainer width="100%" height={270}>
          <ComposedChart data={mo} margin={{top:10,right:50,left:16,bottom:4}}>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis yAxisId="left" tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={f$}/>
            <YAxis yAxisId="right" orientation="right" tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={v=>`$${v}`}/>
            <Tooltip content={<Tip fmt={fF}/>}/>
            <Bar yAxisId="left" dataKey="rev" fill={pc} radius={[4,4,0,0]} name="Revenue" barSize={18} opacity={0.75}/>
            <Line yAxisId="right" type="monotone" dataKey="gpr" stroke={C.txL} strokeWidth={1.5} strokeDasharray="4 3" name="GPR" dot={false} data={rpuData}/>
          </ComposedChart>
        </ResponsiveContainer>
      </Card>

      <Card title="Gross-to-Net Waterfall" sub="From GPR to total revenue">
        {(()=>{
          const mx=Math.max(...g2n.map(i=>Math.abs(i.v)));
          return(<div style={{display:"flex",flexDirection:"column",gap:8}}>
            {g2n.map((item,i)=>{
              const isT=item.n==='Net Rental Income'||item.n==='Total Revenue'||item.n==='Gross Potential Rent';
              const pct=gpr?Math.round(Math.abs(item.v)/gpr*100):0;
              return(<div key={i} style={{display:"flex",alignItems:"center",gap:8}}>
                <div style={{width:105,textAlign:"right",fontSize:10.5,fontWeight:isT?650:400,color:isT?C.navy:C.txM}}>{item.n}</div>
                <div style={{flex:1,height:18,background:C.alt,borderRadius:4,overflow:"hidden"}}>
                  <div style={{height:"100%",width:`${Math.abs(item.v)/mx*100}%`,background:item.c,borderRadius:4,opacity:isT?0.85:0.6}}/></div>
                <div style={{width:60,textAlign:"right",fontSize:11,fontWeight:isT?650:500,color:item.v<0?C.red:C.navy,fontFamily:"'JetBrains Mono',monospace"}}>{f$(item.v)}</div>
                <div style={{width:32,textAlign:"right",fontSize:9.5,color:C.txL}}>{item.n==='Gross Potential Rent'?'':pct+'%'}</div>
              </div>);})}
          </div>);
        })()}
      </Card>
    </div>

    <div style={{display:"grid",gridTemplateColumns:"1fr 1fr",gap:16}}>
      <Card title="Vacancy Loss Trend" sub="Monthly vacancy as $ and % of GPR">
        <ResponsiveContainer width="100%" height={240}>
          <ComposedChart data={mo.map(m=>({...m,vacAbs:Math.abs(m.vac),vacPct:m.gpr?Math.round(Math.abs(m.vac)/m.gpr*1000)/10:0}))} margin={{top:10,right:50,left:16,bottom:4}}>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis yAxisId="left" tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={f$}/>
            <YAxis yAxisId="right" orientation="right" tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={v=>`${v}%`}/>
            <Tooltip content={<Tip fmt={(v,name)=>name==='Vacancy %'?v+'%':fF(v)}/>}/>
            <Bar yAxisId="left" dataKey="vacAbs" fill={C.red} radius={[3,3,0,0]} name="Vacancy Loss $" barSize={16} opacity={0.65}/>
            <Line yAxisId="right" type="monotone" dataKey="vacPct" stroke={C.orange} strokeWidth={2.5} name="Vacancy %" dot={{fill:C.orange,r:3,strokeWidth:0}}/>
          </ComposedChart>
        </ResponsiveContainer>
      </Card>

      <Card title="Revenue Adjustments" sub="Toggle between adjustment categories" noPad>
        {(()=>{
          const ad=prop.adj_detail;
          if(!ad) return <div style={{padding:20,color:C.txL,fontSize:11}}>No detail data</div>;
          const cats=[
            {id:'all',label:'All',color:C.orange},
            {id:'concessions',label:'Concessions',color:C.red},
            {id:'bad_debt',label:'Bad Debt',color:C.purple},
            {id:'other',label:'Model/Service',color:C.teal},
          ];
          const activeCat=cats.find(c=>c.id===adjCat)||cats[0];

          // Build monthly data
          let chartData;
          if(adjCat==='all'){
            chartData=prop.months.map((m,i)=>{
              const conc=Math.abs((ad.concessions?.monthly?.[i])||0);
              const bd=Math.abs((ad.bad_debt?.monthly?.[i])||0);
              const oth=Math.abs((ad.other?.monthly?.[i])||0);
              return{mo:m,Concessions:conc,'Bad Debt':bd,'Model/Service':oth};
            });
          } else {
            const d=ad[adjCat];
            chartData=prop.months.map((m,i)=>({mo:m,value:Math.abs((d?.monthly?.[i])||0)}));
          }

          const total=adjCat==='all'?
            Math.abs(ad.concessions?.total||0)+Math.abs(ad.bad_debt?.total||0)+Math.abs(ad.other?.total||0):
            Math.abs(ad[adjCat]?.total||0);
          const items=adjCat!=='all'?(ad[adjCat]?.items||[]):[];

          return(<div style={{padding:"16px 20px"}}>
            <div style={{display:"flex",gap:5,marginBottom:12}}>
              {cats.map(c=>(<button key={c.id} onClick={()=>setAdjCat(c.id)} style={{padding:"4px 12px",fontSize:10.5,fontWeight:adjCat===c.id?650:400,background:adjCat===c.id?c.color+"18":"transparent",color:adjCat===c.id?c.color:C.txL,border:`1px solid ${adjCat===c.id?c.color+"44":C.border}`,borderRadius:6,cursor:"pointer",fontFamily:"inherit"}}>{c.label}</button>))}
            </div>
            <div style={{display:"flex",justifyContent:"space-between",marginBottom:8}}>
              <span style={{fontSize:11,color:C.txM}}>Total: <strong style={{color:C.navy}}>{f$(total)}</strong></span>
              <span style={{fontSize:11,color:C.txM}}>{k.adj?Math.round(total/Math.abs(k.adj)*100):0}% of total adjustments</span>
            </div>
            <ResponsiveContainer width="100%" height={170}>
              <BarChart data={chartData} margin={{top:4,right:8,left:8,bottom:4}}>
                <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
                <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:9}} axisLine={{stroke:C.border}} tickLine={false}/>
                <YAxis tick={{fill:C.txL,fontSize:9}} axisLine={false} tickLine={false} tickFormatter={f$}/>
                <Tooltip content={<Tip fmt={fF}/>}/>
                {adjCat==='all'&&<Bar dataKey="Concessions" stackId="a" fill={C.red} barSize={16}/>}
                {adjCat==='all'&&<Bar dataKey="Bad Debt" stackId="a" fill={C.purple}/>}
                {adjCat==='all'&&<Bar dataKey="Model/Service" stackId="a" fill={C.teal} radius={[3,3,0,0]}/>}
                {adjCat!=='all'&&<Bar dataKey="value" fill={activeCat.color} radius={[3,3,0,0]} name={activeCat.label} barSize={16} opacity={0.75}/>}
              </BarChart>
            </ResponsiveContainer>
            {adjCat!=='all'&&items.length>0&&(
              <div style={{marginTop:10,borderTop:`1px solid ${C.borderL}`,paddingTop:8}}>
                {items.map((it,i)=>(<div key={i} style={{display:"flex",justifyContent:"space-between",padding:"3px 0"}}>
                  <span style={{fontSize:10.5,color:C.txM}}>{it.label}</span>
                  <span style={{fontSize:10.5,fontWeight:600,color:C.navy,fontFamily:"'JetBrains Mono',monospace"}}>{fF(Math.abs(it.total))}</span>
                </div>))}
              </div>
            )}
          </div>);
        })()}
      </Card>
    </div>

    <Card title="Revenue Per Unit" sub="Monthly GPR, net rental, and total revenue per unit">
      <ResponsiveContainer width="100%" height={220}>
        <ComposedChart data={rpuData} margin={{top:10,right:16,left:16,bottom:4}}>
          <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
          <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
          <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={v=>`$${v}`}/>
          <Tooltip content={<Tip fmt={v=>`$${fN(v)}`}/>}/>
          <Bar dataKey="rev" fill={pc} radius={[3,3,0,0]} name="Total Rev/Unit" barSize={14} opacity={0.7}/>
          <Line type="monotone" dataKey="gpr" stroke={C.txL} strokeWidth={1.5} strokeDasharray="4 3" name="GPR/Unit" dot={false}/>
          <Line type="monotone" dataKey="rental" stroke={C.green} strokeWidth={2.5} name="Net Rental/Unit" dot={{fill:C.green,r:3,strokeWidth:0}}/>
        </ComposedChart>
      </ResponsiveContainer>
    </Card>
  </div>);
}

function PropExpenses({prop,pc}){
  const k=prop.kpis;
  const sorted=[...prop.exp_cats].sort((a,b)=>b.v-a.v);
  const mx=sorted[0]?.v||1;
  const units=prop.units;

  // Controllable vs Non-Controllable
  const nonCtrl=sorted.filter(e=>e.n==='Insurance & Taxes').reduce((s,e)=>s+e.v,0);
  const ctrl=k.opex-nonCtrl;
  const ctrlPct=k.opex?Math.round(ctrl/k.opex*100):0;

  // Per-unit monthly OpEx
  const opexPU=prop.exp_mo.map(m=>{
    const total=Object.entries(m).filter(([k])=>k!=='mo').reduce((s,[,v])=>s+v,0);
    return{mo:m.mo,opex:Math.round(total/units),ctrl:Math.round((total-(m['Ins & Tax']||0))/units),nonCtrl:Math.round((m['Ins & Tax']||0)/units)};
  });

  // Budget variance by category
  const bgt=prop.budget;
  const budgetCats=bgt?bgt.stmt.filter(l=>l.t==='sub'&&l.a&&l.a!==0&&['Payroll & Benefits','G&A','Management Fee','Marketing','Contract Services','Repair & Maintenance','Turnover','Utilities','Insurance & Taxes'].includes(l.n)):[];

  // H1 vs H2 comparison for trend detection
  const h1=prop.exp_mo.slice(0,6);
  const h2=prop.exp_mo.slice(6,12);
  const catKeys=Object.keys(prop.exp_mo[0]||{}).filter(k=>k!=='mo');
  const movers=catKeys.map(key=>{
    const h1sum=h1.reduce((s,m)=>s+(m[key]||0),0);
    const h2sum=h2.reduce((s,m)=>s+(m[key]||0),0);
    const chg=h1sum?Math.round((h2sum-h1sum)/h1sum*100):0;
    return{n:key,h1:h1sum,h2:h2sum,chg,diff:h2sum-h1sum};
  }).sort((a,b)=>Math.abs(b.diff)-Math.abs(a.diff)).slice(0,5);

  return(<div style={{display:"flex",flexDirection:"column",gap:16}}>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(155px,1fr))",gap:14}}>
      <Metric label="Total OpEx" value={f$(k.opex)} sub={`${fP(k.opex_ratio)} of revenue`} accent small/>
      <Metric label="OpEx / Unit" value={fF(k.opex_pu)} sub={`Portfolio avg: ${fF(Math.round(D.portfolio.total_opex/D.portfolio.total_units))}`} small/>
      <Metric label="Controllable" value={f$(ctrl)} sub={`${ctrlPct}% of OpEx · ${fF(Math.round(ctrl/units))}/unit`} small/>
      <Metric label="Non-Controllable" value={f$(nonCtrl)} sub={`${100-ctrlPct}% of OpEx (Ins & Tax)`} small/>
      <Metric label="CapEx" value={f$(k.capex)} sub={`${fF(Math.round(k.capex/units))}/unit`} small/>
      {bgt&&<Metric label="2026 Budget OpEx" value={f$(bgt.kpis.opex)} sub={`${bgt.kpis.opex>k.opex?"+":""}${((bgt.kpis.opex-k.opex)/k.opex*100).toFixed(1)}% vs actual`} small/>}
    </div>

    <div style={{display:"grid",gridTemplateColumns:"5fr 3fr",gap:16}}>
      <Card title="Expense Categories" sub={bgt?"Actual vs 2026 Budget":"12-month total"}>
        <div style={{display:"flex",flexDirection:"column",gap:7}}>
          {sorted.map((e,i)=>{
            const bLine=budgetCats.find(bl=>bl.n===e.n);
            const bVal=bLine?.a;
            const var$=bVal?e.v-bVal:null;
            return(<div key={i} style={{display:"flex",alignItems:"center",gap:8}}>
              <div style={{width:90,textAlign:"right",fontSize:10.5,fontWeight:500,color:C.txM,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>{e.n}</div>
              <div style={{flex:1,height:18,background:C.alt,borderRadius:4,overflow:"hidden",position:"relative"}}>
                <div style={{height:"100%",width:`${e.v/mx*100}%`,background:PAL[i%PAL.length],borderRadius:4,opacity:0.7}}/>
                {bVal&&<div style={{position:"absolute",top:0,left:`${bVal/mx*100}%`,width:2,height:"100%",background:C.navy,opacity:0.5}}/>}
                <span style={{position:"absolute",right:5,top:1,fontSize:9,fontWeight:600,color:C.txM}}>{Math.round(e.v/k.opex*100)}%</span></div>
              <div style={{width:55,textAlign:"right",fontSize:11,fontWeight:600,color:C.navy,fontFamily:"'JetBrains Mono',monospace"}}>{f$(e.v)}</div>
              {bgt&&<div style={{width:50,textAlign:"right",fontSize:9.5,fontWeight:500,color:var$!=null?(var$>0?C.red:C.green):C.txL}}>{var$!=null?`${var$>0?"+":""}${f$(var$)}`:"–"}</div>}
            </div>);
          })}
        </div>
        {bgt&&<div style={{fontSize:9.5,color:C.txL,marginTop:8,textAlign:"right"}}>Line = 2026 budget · Red = over budget</div>}
      </Card>

      <Card title="H1 vs H2 Movers" sub="Biggest expense shifts Jan–Jun vs Jul–Dec">
        <div style={{display:"flex",flexDirection:"column",gap:10,marginTop:4}}>
          {movers.map((m,i)=>(<div key={i}>
            <div style={{display:"flex",justifyContent:"space-between",marginBottom:3}}>
              <span style={{fontSize:11,fontWeight:500,color:C.txM}}>{m.n}</span>
              <span style={{fontSize:11,fontWeight:600,color:m.chg>5?C.red:m.chg<-5?C.green:C.txM,fontFamily:"'JetBrains Mono',monospace"}}>{m.chg>=0?"+":""}{m.chg}%</span>
            </div>
            <div style={{display:"flex",gap:4,alignItems:"center"}}>
              <div style={{flex:1,height:10,background:C.navy,borderRadius:3,opacity:0.5}}/>
              <div style={{flex:1,height:10,background:m.chg>5?C.red:m.chg<-5?C.green:C.blue,borderRadius:3,opacity:0.6}}/>
            </div>
            <div style={{display:"flex",justifyContent:"space-between",marginTop:2}}>
              <span style={{fontSize:9,color:C.txL}}>H1: {f$(m.h1)}</span>
              <span style={{fontSize:9,color:C.txL}}>H2: {f$(m.h2)}</span>
            </div>
          </div>))}
        </div>
      </Card>
    </div>

    <div style={{display:"grid",gridTemplateColumns:"1fr 1fr",gap:16}}>
      <Card title="Monthly OpEx Per Unit" sub="Controllable vs non-controllable">
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={opexPU} margin={{top:10,right:16,left:16,bottom:4}}>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={v=>`$${v}`}/>
            <Tooltip content={<Tip fmt={v=>`$${fN(v)}`}/>}/>
            <Bar dataKey="ctrl" stackId="a" fill={C.blue} name="Controllable/Unit" barSize={16}/>
            <Bar dataKey="nonCtrl" stackId="a" fill={C.orange} name="Ins & Tax/Unit" radius={[3,3,0,0]}/>
          </BarChart>
        </ResponsiveContainer>
      </Card>

      <Card title="Monthly Expense Trend" sub="Stacked by category">
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={prop.exp_mo} margin={{top:10,right:16,left:16,bottom:4}}>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="mo" tick={{fill:C.txL,fontSize:10}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={f$}/>
            <Tooltip content={<Tip fmt={fF}/>}/>
            {Object.keys(prop.exp_mo[0]||{}).filter(k=>k!=='mo').map((key,i,arr)=>(
              <Bar key={key} dataKey={key} stackId="a" fill={PAL[i%PAL.length]} name={key} radius={i===arr.length-1?[3,3,0,0]:[0,0,0,0]}/>))}
          </BarChart>
        </ResponsiveContainer>
      </Card>
    </div>
  </div>);
}

function PropStatement({prop}){
  const[expanded,setExpanded]=useState(false);
  return(<div style={{display:"flex",flexDirection:"column",gap:16}}>
    <div style={{display:"flex",justifyContent:"flex-end"}}>
      <button onClick={()=>setExpanded(!expanded)} style={{padding:"7px 14px",fontSize:11.5,background:C.card,border:`1px solid ${C.border}`,borderRadius:8,cursor:"pointer",fontFamily:"inherit",color:C.txM,fontWeight:500}}>
        {expanded?"Summary Only":"Show All Months"}</button>
    </div>
    <Card style={{padding:0}} noPad>
      <div style={{overflowX:"auto"}}>
        <table style={{width:expanded?"100%":"auto",borderCollapse:"collapse",minWidth:expanded?1100:400}}>
          <thead><tr style={{background:C.alt}}>
            <th style={{padding:"10px 12px",textAlign:"left",fontSize:9.5,fontWeight:600,color:C.txL,textTransform:"uppercase",letterSpacing:"1.2px",position:"sticky",left:0,background:C.alt,zIndex:2,minWidth:190,borderBottom:`2px solid ${C.border}`}}>Account</th>
            {expanded&&prop.months.map((m,i)=>(<th key={i} style={{padding:"10px 8px",textAlign:"right",fontSize:9.5,fontWeight:600,color:C.txL,letterSpacing:"0.5px",borderBottom:`2px solid ${C.border}`,minWidth:72,whiteSpace:"nowrap"}}>{m}</th>))}
            <th style={{padding:"10px 12px",textAlign:"right",fontSize:9.5,fontWeight:700,color:C.navy,letterSpacing:"1px",borderBottom:`2px solid ${C.border}`,minWidth:85,background:C.goldBg}}>12-MONTH</th>
          </tr></thead>
          <tbody>
            {prop.stmt.map((line,idx)=>{
              const isHdr=line.t==='hdr',isGrand=line.t==='grand',isTotal=line.t==='total',isSub=line.t==='sub';
              const bg=isHdr?C.alt:isGrand?"rgba(39,59,86,0.04)":"transparent";
              const fw=isGrand?700:isTotal?650:isSub?600:400;
              const fs=isGrand?12:isSub?11.5:11;
              const clr=isGrand||isTotal?C.navy:C.txM;
              const bt=isGrand?`2px solid ${C.navy}22`:"none";
              const bb=isGrand?`2px solid ${C.navy}22`:`1px solid ${C.borderL}`;
              if(isHdr)return(<tr key={idx}><td colSpan={20} style={{padding:"12px 12px 5px",fontWeight:700,fontSize:12,color:C.navy,background:C.alt}}>{line.n}</td></tr>);
              const pl=line.l*16+8;
              return(<tr key={idx} style={{background:bg}}>
                <td style={{padding:"6px 12px",paddingLeft:pl,position:"sticky",left:0,zIndex:1,background:bg||C.card,fontWeight:fw,fontSize:fs,color:clr,borderTop:bt,borderBottom:bb,whiteSpace:"nowrap"}}>{line.n}</td>
                {expanded&&line.m?.map((v,i)=>(<td key={i} style={{padding:"6px 8px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:fs,fontWeight:isGrand?700:fw,color:v<0&&!isGrand?C.red:clr,borderTop:bt,borderBottom:bb}}>{v!==0?v.toLocaleString():"–"}</td>))}
                {expanded&&!line.m&&prop.months.map((_,i)=>(<td key={i} style={{padding:"6px 8px",borderTop:bt,borderBottom:bb}}>–</td>))}
                <td style={{padding:"6px 12px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:isGrand?12.5:fs,fontWeight:isGrand?750:isTotal?650:500,color:line.a!=null?(line.a<0&&!isGrand?C.red:C.navy):C.txL,background:C.goldBg,borderTop:bt,borderBottom:bb}}>{line.a!=null&&line.a!==0?line.a.toLocaleString():"–"}</td>
              </tr>);
            })}
          </tbody>
        </table>
      </div>
    </Card>
  </div>);
}


function PropAnnual({prop,pc}){
  const yoy=prop.yoy;
  if(!yoy)return null;
  const chart=yoy.yoy_chart.filter(c=>c.rev>0);
  const latest=chart[chart.length-1]||{};
  const prev=chart.length>=2?chart[chart.length-2]:null;
  const revChg=prev&&prev.rev?((latest.rev-prev.rev)/prev.rev*100).toFixed(1):null;
  const noiChg=prev&&prev.noi>0?((latest.noi-prev.noi)/prev.noi*100).toFixed(1):null;
  const activeYears=chart.map(c=>c.year);

  return(<div style={{display:"flex",flexDirection:"column",gap:18}}>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(170px,1fr))",gap:14}}>
      <Metric label={`${latest.year} Revenue`} value={f$(latest.rev)} sub={revChg?`${revChg>=0?"+":""}${revChg}% vs ${prev.year}`:"First full year"} accent small/>
      <Metric label={`${latest.year} NOI`} value={f$(latest.noi)} sub={`${fP(latest.noi_margin)} margin${noiChg?` · ${noiChg>=0?"+":""}${noiChg}%`:""}`} small/>
      <Metric label={`${latest.year} OpEx`} value={f$(latest.opex)} sub={prev?`${prev.year}: ${f$(prev.opex)}`:"–"} small/>
      <Metric label={`${latest.year} Net Income`} value={f$(latest.ni)} sub={prev?`${prev.year}: ${f$(prev.ni)}`:"–"} small/>
    </div>

    <div style={{display:"grid",gridTemplateColumns:"5fr 3fr",gap:16}}>
      <Card title="Revenue & NOI by Year" sub={`${activeYears[0]}–${activeYears[activeYears.length-1]} annual trend`}>
        <ResponsiveContainer width="100%" height={280}>
          <ComposedChart data={chart} margin={{top:10,right:16,left:16,bottom:4}}>
            <defs><linearGradient id={`ga_${prop.id}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={pc} stopOpacity={0.10}/><stop offset="100%" stopColor={pc} stopOpacity={0.01}/></linearGradient></defs>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="year" tick={{fill:C.txL,fontSize:11}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={f$}/>
            <Tooltip content={<Tip fmt={fF}/>}/>
            <Area type="monotone" dataKey="rev" stroke={pc} fill={`url(#ga_${prop.id})`} strokeWidth={2.5} name="Revenue" dot={false}/>
            <Line type="monotone" dataKey="noi" stroke={C.green} strokeWidth={2.5} name="NOI" dot={{fill:C.green,r:4,strokeWidth:0}}/>
            <Line type="monotone" dataKey="opex" stroke={C.red} strokeWidth={1.5} strokeDasharray="4 3" name="OpEx" dot={false}/>
          </ComposedChart>
        </ResponsiveContainer>
      </Card>

      <Card title="NOI Margin Trend" sub="Operating efficiency over time">
        <ResponsiveContainer width="100%" height={280}>
          <AreaChart data={chart} margin={{top:10,right:16,left:16,bottom:4}}>
            <defs><linearGradient id={`gm_${prop.id}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={C.green} stopOpacity={0.10}/><stop offset="100%" stopColor={C.green} stopOpacity={0.01}/></linearGradient></defs>
            <CartesianGrid strokeDasharray="3 3" stroke={C.borderL}/>
            <XAxis dataKey="year" tick={{fill:C.txL,fontSize:11}} axisLine={{stroke:C.border}} tickLine={false}/>
            <YAxis tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={v=>`${v}%`} domain={[0,'auto']}/>
            <Tooltip content={<Tip fmt={v=>`${v}%`}/>}/>
            <Area type="monotone" dataKey="noi_margin" stroke={C.green} fill={`url(#gm_${prop.id})`} strokeWidth={2.5} name="NOI Margin" dot={{fill:C.green,r:4,strokeWidth:0}}/>
          </AreaChart>
        </ResponsiveContainer>
      </Card>
    </div>

    {/* YTD Comparison */}
    {yoy.ytd?.rev?.current>0&&<Card title="Year-to-Date Comparison" sub={`Full Year ${activeYears[activeYears.length-1]} vs Prior Year`}>
      <div style={{display:"grid",gridTemplateColumns:"repeat(4,1fr)",gap:16}}>
        {[{l:"Revenue",d:yoy.ytd.rev},{l:"OpEx",d:yoy.ytd.opex},{l:"NOI",d:yoy.ytd.noi},{l:"Net Income",d:yoy.ytd.ni}].map((item,i)=>{
          const pct=item.d?.prior?Math.round((item.d.current-item.d.prior)/Math.abs(item.d.prior)*100):0;
          return item.d?(<div key={i} style={{textAlign:"center"}}>
            <div style={{fontSize:9.5,color:C.txL,textTransform:"uppercase",letterSpacing:"1px",fontWeight:600}}>{item.l}</div>
            <div style={{fontSize:20,fontWeight:700,color:C.navy,marginTop:4}}>{f$(item.d.current)}</div>
            <div style={{fontSize:11,color:C.txL,marginTop:2}}>Prior: {f$(item.d.prior)}</div>
            <div style={{fontSize:11,color:item.d.diff>=0?C.green:C.red,fontWeight:600,marginTop:2}}>{item.d.diff>=0?"+":""}{fF(item.d.diff)} ({pct>=0?"+":""}{pct}%)</div>
          </div>):null;
        })}
      </div>
    </Card>}

    {/* Annual Income Statement */}
    <Card title="Annual Income Statement" sub={`${activeYears[0]}–${activeYears[activeYears.length-1]} year-over-year`} noPad>
      <div style={{overflowX:"auto"}}>
        <table style={{width:"100%",borderCollapse:"collapse",minWidth:500}}>
          <thead><tr style={{background:C.alt}}>
            <th style={{padding:"10px 12px",textAlign:"left",fontSize:9.5,fontWeight:600,color:C.txL,textTransform:"uppercase",letterSpacing:"1.2px",borderBottom:`2px solid ${C.border}`,minWidth:200}}>Account</th>
            {activeYears.map(y=>(<th key={y} style={{padding:"10px 12px",textAlign:"right",fontSize:10,fontWeight:y===activeYears[activeYears.length-1]?700:600,color:y===activeYears[activeYears.length-1]?C.navy:C.txL,letterSpacing:"0.5px",borderBottom:`2px solid ${C.border}`,minWidth:100,background:y===activeYears[activeYears.length-1]?C.goldBg:"transparent"}}>{y}</th>))}
          </tr></thead>
          <tbody>
            {yoy.yoy_stmt.map((line,idx)=>{
              const isHdr=line.t==='hdr',isGrand=line.t==='grand',isTotal=line.t==='total',isSub=line.t==='sub';
              const bg=isHdr?C.alt:isGrand?"rgba(39,59,86,0.04)":"transparent";
              const fw=isGrand?700:isTotal?650:isSub?600:400;
              const fs=isGrand?12.5:isSub?12:11.5;
              const clr=isGrand||isTotal?C.navy:C.txM;
              const bt=isGrand?`2px solid ${C.navy}22`:"none";
              const bb=isGrand?`2px solid ${C.navy}22`:`1px solid ${C.borderL}`;
              if(isHdr)return(<tr key={idx}><td colSpan={activeYears.length+1} style={{padding:"14px 12px 6px",fontWeight:700,fontSize:12.5,color:C.navy,background:C.alt}}>{line.n}</td></tr>);
              const pl=line.l*16+12;
              return(<tr key={idx} style={{background:bg}}>
                <td style={{padding:"8px 12px",paddingLeft:pl,fontWeight:fw,fontSize:fs,color:clr,borderTop:bt,borderBottom:bb,whiteSpace:"nowrap"}}>{line.n}</td>
                {activeYears.map(y=>{
                  const v=line.y?.[y];
                  const isLatest=y===activeYears[activeYears.length-1];
                  return(<td key={y} style={{padding:"8px 12px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:fs,fontWeight:isGrand&&isLatest?750:isGrand?700:fw,color:v!=null&&v<0&&!isGrand?C.red:clr,borderTop:bt,borderBottom:bb,background:isLatest?C.goldBg:"transparent"}}>{v!=null&&v!==0?v.toLocaleString():"–"}</td>);
                })}
              </tr>);
            })}
          </tbody>
        </table>
      </div>
    </Card>
  </div>);
}

function PropBudget({prop,pc}){
  const k=prop.kpis;
  const b=prop.budget;
  if(!b) return null;
  const bk=b.kpis;
  const[expanded,setExpanded]=useState(false);

  const noiDelta=bk.noi-k.noi;
  const niDelta=bk.ni-k.ni;

  // Comparison bars
  const bars=[
    {n:'Revenue',a:k.rev,b:bk.rev},
    {n:'OpEx',a:k.opex,b:bk.opex},
    {n:'NOI',a:k.noi,b:bk.noi},
    {n:'Interest',a:k.interest,b:bk.interest},
    {n:'CapEx',a:k.capex,b:bk.capex},
    {n:'Net Income',a:k.ni,b:bk.ni},
  ];
  if(k.ancf!==k.ni||bk.ancf!==bk.ni) bars.push({n:'Adj NCF',a:k.ancf,b:bk.ancf});

  return(<div style={{display:"flex",flexDirection:"column",gap:18}}>
    {/* KPIs */}
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(170px,1fr))",gap:14}}>
      <Metric label="2026 Budget Revenue" value={f$(bk.rev)} sub={`2025 Actual: ${f$(k.rev)} (${((bk.rev-k.rev)/k.rev*100).toFixed(1)}%)`} accent small/>
      <Metric label="2026 Budget NOI" value={f$(bk.noi)} sub={`${fP(bk.noi_margin)} margin (${noiDelta>=0?"+":""}${f$(noiDelta)})`} small/>
      <Metric label="2026 Budget OpEx" value={f$(bk.opex)} sub={`2025: ${f$(k.opex)} (${((bk.opex-k.opex)/k.opex*100).toFixed(1)}%)`} small/>
      <Metric label="2026 Budget Net Income" value={f$(bk.ni)} sub={`${niDelta>=0?"+":""}${fF(niDelta)} vs 2025`} small/>
      <Metric label="2026 Budget Adj NCF" value={f$(bk.ancf)} sub={bk.ancf!==bk.ni?"After mortgage principal":"Equals net income"} small/>
    </div>

    {/* Actual vs Budget chart */}
    <Card title="2025 Actual vs 2026 Budget" sub="Key P&L line items comparison">
      <ResponsiveContainer width="100%" height={bars.length*46+40}>
        <BarChart data={bars} layout="vertical" margin={{left:90,right:20,top:10,bottom:4}}>
          <CartesianGrid strokeDasharray="3 3" stroke={C.borderL} horizontal={false}/>
          <XAxis type="number" tick={{fill:C.txL,fontSize:10}} axisLine={false} tickLine={false} tickFormatter={f$}/>
          <YAxis type="category" dataKey="n" tick={{fill:C.txM,fontSize:12,fontWeight:500}} axisLine={false} tickLine={false} width={85}/>
          <Tooltip content={<Tip fmt={fF}/>}/>
          <Bar dataKey="a" fill={C.navy} name="2025 Actual" barSize={14} radius={[0,4,4,0]} opacity={0.75}/>
          <Bar dataKey="b" fill={C.gold} name="2026 Budget" barSize={14} radius={[0,4,4,0]} opacity={0.75}/>
        </BarChart>
      </ResponsiveContainer>
      <div style={{display:"flex",gap:20,justifyContent:"center",marginTop:8}}>
        <div style={{display:"flex",alignItems:"center",gap:5,fontSize:11,color:C.txM}}>
          <span style={{width:10,height:10,borderRadius:2,background:C.navy,opacity:0.75}}/> 2025 Actual</div>
        <div style={{display:"flex",alignItems:"center",gap:5,fontSize:11,color:C.txM}}>
          <span style={{width:10,height:10,borderRadius:2,background:C.gold,opacity:0.75}}/> 2026 Budget</div>
      </div>
    </Card>

    {/* Budget P&L table with monthly detail */}
    <div style={{display:"flex",justifyContent:"space-between",alignItems:"center"}}>
      <div style={{fontSize:11,color:C.txL}}>2026 Budget · Monthly detail with 2025 actual comparison</div>
      <button onClick={()=>setExpanded(!expanded)} style={{padding:"7px 14px",fontSize:11.5,background:C.card,border:`1px solid ${C.border}`,borderRadius:8,cursor:"pointer",fontFamily:"inherit",color:C.txM,fontWeight:500}}>
        {expanded?"Summary Only":"Show All Months"}</button>
    </div>
    <Card style={{padding:0}} noPad>
      <div style={{overflowX:"auto"}}>
        <table style={{width:expanded?"100%":"auto",borderCollapse:"collapse",minWidth:expanded?1200:500}}>
          <thead><tr style={{background:C.alt}}>
            <th style={{padding:"10px 12px",textAlign:"left",fontSize:9.5,fontWeight:600,color:C.txL,textTransform:"uppercase",letterSpacing:"1.2px",position:"sticky",left:0,background:C.alt,zIndex:2,minWidth:190,borderBottom:`2px solid ${C.border}`}}>Account</th>
            {expanded&&b.months.map((m,i)=>(<th key={i} style={{padding:"10px 8px",textAlign:"right",fontSize:9.5,fontWeight:600,color:C.txL,letterSpacing:"0.5px",borderBottom:`2px solid ${C.border}`,minWidth:72,whiteSpace:"nowrap"}}>{m}</th>))}
            <th style={{padding:"10px 12px",textAlign:"right",fontSize:9.5,fontWeight:700,color:C.gold,letterSpacing:"1px",borderBottom:`2px solid ${C.border}`,minWidth:90,background:C.goldBg}}>2026 Budget</th>
            <th style={{padding:"10px 12px",textAlign:"right",fontSize:9.5,fontWeight:700,color:C.navy,letterSpacing:"1px",borderBottom:`2px solid ${C.border}`,minWidth:90}}>2025 Actual</th>
            <th style={{padding:"10px 12px",textAlign:"right",fontSize:9.5,fontWeight:600,color:C.txL,letterSpacing:"1px",borderBottom:`2px solid ${C.border}`,minWidth:80}}>$ Variance</th>
            <th style={{padding:"10px 12px",textAlign:"right",fontSize:9.5,fontWeight:600,color:C.txL,letterSpacing:"1px",borderBottom:`2px solid ${C.border}`,minWidth:65}}>% Chg</th>
          </tr></thead>
          <tbody>
            {b.stmt.map((line,idx)=>{
              const isHdr=line.t==='hdr',isGrand=line.t==='grand',isTotal=line.t==='total',isSub=line.t==='sub';
              const bg=isHdr?C.alt:isGrand?"rgba(198,146,20,0.03)":"transparent";
              const fw=isGrand?700:isTotal?650:isSub?600:400;
              const fs=isGrand?12:isSub?11.5:11;
              const clr=isGrand||isTotal?C.navy:C.txM;
              const bt=isGrand?`2px solid ${C.gold}33`:"none";
              const bb=isGrand?`2px solid ${C.gold}33`:`1px solid ${C.borderL}`;
              if(isHdr)return(<tr key={idx}><td colSpan={20} style={{padding:"12px 12px 5px",fontWeight:700,fontSize:12,color:C.navy,background:C.alt}}>{line.n}</td></tr>);
              const pl=line.l*16+8;
              // Find matching 2025 actual line
              const actLine=prop.stmt.find(al=>al.n===line.n);
              const actVal=actLine?.a;
              const budVal=line.a;
              const diff=budVal!=null&&actVal!=null?budVal-actVal:null;
              const diffPct=diff!=null&&actVal?Math.round(diff/Math.abs(actVal)*1000)/10:null;
              return(<tr key={idx} style={{background:bg}}>
                <td style={{padding:"6px 12px",paddingLeft:pl,position:"sticky",left:0,zIndex:1,background:bg||C.card,fontWeight:fw,fontSize:fs,color:clr,borderTop:bt,borderBottom:bb,whiteSpace:"nowrap"}}>{line.n}</td>
                {expanded&&line.m?.map((v,i)=>(<td key={i} style={{padding:"6px 8px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:fs,fontWeight:isGrand?700:fw,color:v<0&&!isGrand?C.red:clr,borderTop:bt,borderBottom:bb}}>{v!==0?v.toLocaleString():"–"}</td>))}
                {expanded&&!line.m&&b.months.map((_,i)=>(<td key={i} style={{padding:"6px 8px",borderTop:bt,borderBottom:bb}}>–</td>))}
                <td style={{padding:"6px 12px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:isGrand?12.5:fs,fontWeight:isGrand?750:isTotal?650:500,color:budVal!=null?(budVal<0&&!isGrand?C.red:C.gold):C.txL,background:C.goldBg,borderTop:bt,borderBottom:bb}}>{budVal!=null&&budVal!==0?budVal.toLocaleString():"–"}</td>
                <td style={{padding:"6px 12px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:isGrand?12.5:fs,fontWeight:isGrand?700:fw,color:actVal!=null?(actVal<0&&!isGrand?C.red:C.navy):C.txL,borderTop:bt,borderBottom:bb}}>{actVal!=null&&actVal!==0?actVal.toLocaleString():"–"}</td>
                <td style={{padding:"6px 12px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:11,fontWeight:isGrand?650:500,color:diff!=null?(diff>=0?C.green:C.red):C.txL,borderTop:bt,borderBottom:bb}}>{diff!=null&&diff!==0?`${diff>=0?"+":""}${diff.toLocaleString()}`:"–"}</td>
                <td style={{padding:"6px 12px",textAlign:"right",fontFamily:"'JetBrains Mono',monospace",fontSize:11,fontWeight:isGrand?650:500,color:diffPct!=null?(diffPct>=0?C.green:C.red):C.txL,borderTop:bt,borderBottom:bb}}>{diffPct!=null&&diffPct!==0?`${diffPct>=0?"+":""}${diffPct}%`:"–"}</td>
              </tr>);
            })}
          </tbody>
        </table>
      </div>
    </Card>
  </div>);
}