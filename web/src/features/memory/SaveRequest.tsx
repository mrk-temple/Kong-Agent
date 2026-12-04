import {Button} from "../../components/ui/button";

export interface SaveState {status:string;message:string;request_id?:string;digest?:string;command_id?:string;record_id?:string;revision?:number;draft?:{content:string}}
export function SaveRequest({state,busy,onReview}:{state:SaveState;busy:boolean;onReview:()=>void}){
 const reviewable=state.status==="awaiting_confirmation"||state.status==="partial";
 return <div className="notice" role="status" aria-label="长期记忆保存状态"><strong>长期记忆 · {state.status==="committed"?"Core 成功回执":reviewable?"待确认":state.status==="unknown"?"结果未知":state.status==="failed"?"保存失败":"本轮未保存"}</strong><p>{state.message}</p>{state.draft&&<p>{state.draft.content}</p>}{state.record_id&&<small>记录 {state.record_id} · 修订 {state.revision}</small>}{state.command_id&&<small>操作 {state.command_id}</small>}{reviewable&&<Button disabled={busy} onClick={onReview}>{state.status==="partial"?"审阅并恢复加入记忆瓶":"审阅保存请求"}</Button>}</div>;
}
