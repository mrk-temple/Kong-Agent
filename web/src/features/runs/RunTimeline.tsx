import {useEffect,useState} from "react";
import type {AppEvent,Run} from "../../shared/types";

const names:Record<string,string>={model_waiting:"正在请求模型",model_finished:"模型响应结束",model_error:"模型调用失败",model_retry:"准备重试模型",action_started:"开始调用工具",action_finished:"工具执行结束",transition:"进入下一步",completed:"任务完成",paused:"运行暂停",cancelled:"已取消",stopped:"运行停止",failed:"运行失败",action_unknown:"工具结果待确认"};
const time=(value:string)=>new Date(value).toLocaleTimeString("zh-CN",{hour12:false});
const json=(value:unknown)=>JSON.stringify(value,null,2);

export function RunTimeline({run,events}:{run:Run;events:AppEvent[]}){
 const [,tick]=useState(0);
 const running=run.status==="running"||run.driver_active;
 useEffect(()=>{if(!running)return;const timer=setInterval(()=>tick(n=>n+1),1000);return()=>clearInterval(timer);},[running]);
 // Snapshots retain a run's history even when it has fallen out of the global SSE window.
 const indexed=new Map<number,any>();
 for(const event of run.run_events||[])indexed.set(event.sequence,event);
 for(const event of events){if(event.run_id!==run.run_id)continue;const item=event.data?.runtime_event;if(item)indexed.set(item.sequence,item);}
 const all=[...indexed.values()].sort((a,b)=>a.sequence-b.sequence);
 const latest=all.at(-1),waiting=[...all].reverse().find(e=>e.kind==="model_waiting");
 const receiving=[...all].reverse().find(e=>e.kind==="model_output"&&e.turn===waiting?.turn);
 const requestActive=running&&waiting&&!all.some(e=>e.sequence>waiting.sequence&&e.kind==="model_finished");
 const elapsed=waiting?Math.max(0,Math.floor((Date.now()-Date.parse(waiting.timestamp))/1000)):0;
 const entries=all.filter(e=>names[e.kind]&&e.kind!=="model_finished").slice(-60);
 const tokens=run.metrics?.tokens;
 return <section className="run-timeline" aria-label="运行过程">
  <div className="run-timeline-heading"><strong>运行过程</strong><span>模型 {run.metrics?.model_calls||0} 次 · 工具 {run.metrics?.tool_calls||0} 次{tokens?.total_tokens?` · ${tokens.total_tokens.toLocaleString()} tokens`:""}</span></div>
  {requestActive&&<p className="request-progress" role="status"><span className="pulse-dot"/>第 {waiting.turn} 轮 · 等待模型 {elapsed} 秒{receiving?` · 已接收 ${receiving.data.received_chars.toLocaleString()} 字符`:""}</p>}
  {entries.length?<ol className="run-event-list">{entries.map(event=><li key={event.sequence} className={event.kind==="model_error"?"run-event-error":""}><time>{time(event.timestamp)}</time><div><strong>第 {event.turn} 轮 · {names[event.kind]}</strong>{event.data.tool&&<span> {event.data.tool}{event.data.id?` · ${event.data.id}`:""}{typeof event.data.success==="boolean"?(event.data.success?" · 成功":" · 失败"):""}</span>}{event.data.reason&&["transition","model_retry"].includes(event.kind)&&<span> · {event.data.reason==="provider_json_filter_bypassed"?"JSON 模式返回空白，切换兼容请求（保留格式校验）":event.data.reason==="protocol_repair"?"修复回复格式":event.data.reason}</span>}{event.data.attempt&&<span> · 第 {event.data.attempt}/{event.data.limit} 次重试</span>}{event.data.error&&<p>{event.data.error}</p>}</div></li>)}</ol>:<p className="muted">等待运行事件。</p>}
  {latest?.kind==="model_output"&&!requestActive&&running&&<p className="muted">已收到模型数据，正在校验。</p>}
  {!!run.observations?.length&&<div className="tool-cards">{run.observations.map((item:any)=><details className="tool-card" key={item.action_id}><summary><strong>{item.tool}</strong><span>{item.action_id}</span><span className={item.success?"badge":"badge warning"}>{item.success?"工具成功":"工具失败"}</span></summary>{item.arguments!==undefined&&<><p>调用参数</p><pre>{json(item.arguments)}</pre></>}{item.output!==undefined&&<><p>工具返回</p><pre>{typeof item.output==="string"?item.output:json(item.output)}</pre></>}{item.error&&<p role="alert">{item.error}</p>}{item.arguments===undefined&&<p className="muted">这条历史记录未包含调用参数。</p>}</details>)}</div>}
 </section>;
}
