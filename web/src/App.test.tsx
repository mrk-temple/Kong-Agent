import {afterEach,describe,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import App from "./App";
import {api} from "./shared/api";
vi.mock("./shared/api",()=>({api:vi.fn(),command:()=>"fixture-command",pair:async()=>{},streamEvents:async()=>{},ApiError:class extends Error{}}));
afterEach(()=>{cleanup();vi.resetAllMocks();});
function setup(){
 history.replaceState(null,"","/chat/thread");let run:any=null;
 vi.mocked(api).mockImplementation(async(path:string,method="GET",body?:any)=>{
  if(path==="/threads")return {items:[{thread_id:"thread",title:"fixture"}]};
  if(path==="/model")return {configured:true,model:"offline"};
  if(path==="/memory/bottles")return {items:[]};
  if(path==="/workspace/files")return {items:[{path:"input.csv",bytes:5}],workspace:"E:/synthetic"};
  if(path==="/events/history")return {items:[],cursor:"fixture:0"};
  if(path==="/threads/thread/runs"&&method==="POST"){
   if(body.memory_save)run={run_id:"run",status:"completed",mode:"auto",outcome_kind:"answer_finished",metrics:{},unknown_actions:[],memory_save:{status:"awaiting_confirmation",message:"尚未保存，待你确认",draft:body.memory_save,digest:"fixture-digest",command_id:"save-request:run"}};
   return {run_id:"run"};
  }
  if(path==="/runs/run/memory-save/confirm"){
   run.memory_save={...run.memory_save,status:"committed",message:"Core 成功回执",record_id:"actual-record",revision:1};return run.memory_save;
  }
  if(path==="/threads/thread")return {thread_id:"thread",title:"fixture",runs:run?[run]:[],accepted_messages:[]};
  return {items:[],next_cursor:null};
 });render(<App/>);
}
describe("simple task and save entries",()=>{
 it("CSV template submits source/output without an expected answer",async()=>{
  setup();await screen.findByText("offline");
  fireEvent.change(screen.getByLabelText("下一轮意图"),{target:{value:"task"}});
  fireEvent.click(screen.getByLabelText("自定义验收条件"));
  fireEvent.change(screen.getByLabelText("验收模板"),{target:{value:"csv_row_count"}});
  expect(screen.queryByLabelText("准确内容")).toBeNull();
  fireEvent.change(screen.getByLabelText("CSV 源文件"),{target:{value:"input.csv"}});
  fireEvent.change(screen.getByLabelText("对话输入"),{target:{value:"count rows"}});
  await waitFor(()=>expect(screen.getByLabelText("发送消息").hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByLabelText("发送消息"));
  await waitFor(()=>expect(vi.mocked(api).mock.calls.some(([p,m])=>p==="/threads/thread/runs"&&m==="POST")).toBe(true));
  const payload:any=vi.mocked(api).mock.calls.find(([p,m])=>p==="/threads/thread/runs"&&m==="POST")![2];
  expect(payload.acceptance).toEqual([]);expect(payload.task_template).toEqual({kind:"csv_row_count",source:"input.csv",target:"summary.json"});
 });
 it("AUTO submits a task without a target or prewritten answer",async()=>{
  setup();await screen.findByText("offline");
  fireEvent.change(screen.getByLabelText("下一轮意图"),{target:{value:"task"}});
  expect(screen.queryByLabelText("准确内容")).toBeNull();
  expect(screen.queryByLabelText("验收文件")).toBeNull();
  fireEvent.change(screen.getByLabelText("对话输入"),{target:{value:"整理当前文件并给出结果"}});
  fireEvent.click(screen.getByLabelText("发送消息"));
  await waitFor(()=>expect(vi.mocked(api).mock.calls.some(([p,m])=>p==="/threads/thread/runs"&&m==="POST")).toBe(true));
  const payload:any=vi.mocked(api).mock.calls.find(([p,m])=>p==="/threads/thread/runs"&&m==="POST")![2];
  expect(payload.mode).toBe("auto");expect(payload.intent).toBe("task");expect(payload.acceptance).toEqual([]);
  expect(payload.task_template).toBeUndefined();
 });
 it("disabling optional acceptance does not submit stale exact fields",async()=>{
  setup();await screen.findByText("offline");
  fireEvent.change(screen.getByLabelText("下一轮意图"),{target:{value:"task"}});
  fireEvent.click(screen.getByLabelText("自定义验收条件"));
  fireEvent.change(screen.getByLabelText("验收文件"),{target:{value:"stale.txt"}});
  fireEvent.change(screen.getByLabelText("准确内容"),{target:{value:"stale answer"}});
  fireEvent.click(screen.getByLabelText("自定义验收条件"));
  fireEvent.change(screen.getByLabelText("对话输入"),{target:{value:"直接执行新目标"}});
  fireEvent.click(screen.getByLabelText("发送消息"));
  await waitFor(()=>expect(vi.mocked(api).mock.calls.some(([p,m])=>p==="/threads/thread/runs"&&m==="POST")).toBe(true));
  const payload:any=vi.mocked(api).mock.calls.find(([p,m])=>p==="/threads/thread/runs"&&m==="POST")![2];
  expect(payload.acceptance).toEqual([]);
 });
 it("save intent creates a card and only explicit review confirms its digest",async()=>{
  setup();await screen.findByText("offline");
  fireEvent.change(screen.getByLabelText("下一轮意图"),{target:{value:"remember"}});
  fireEvent.change(screen.getByLabelText("对话输入"),{target:{value:"中文回答"}});
  await waitFor(()=>expect(screen.getByLabelText("发送消息").hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByLabelText("发送消息"));
  await screen.findByText("尚未保存，待你确认");
  expect(vi.mocked(api).mock.calls.some(([p,m])=>p.includes("confirm")&&m==="POST")).toBe(false);
  fireEvent.click(screen.getByRole("button",{name:"审阅保存请求"}));
  fireEvent.click(screen.getByRole("button",{name:"确认这个内容并保存"}));
  await waitFor(()=>expect(vi.mocked(api).mock.calls.some(([p,,b]:any)=>p==="/runs/run/memory-save/confirm"&&b.approved_digest==="fixture-digest")).toBe(true));
  expect(vi.mocked(api).mock.calls.some(([p,m])=>p==="/memory/records"&&m==="POST")).toBe(false);
 });
});
