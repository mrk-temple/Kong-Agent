import {afterEach,describe,expect,it} from "vitest";
import {cleanup,render,screen} from "@testing-library/react";
import {RunTimeline} from "./RunTimeline";
import {SvgResult} from "./SvgResult";

afterEach(cleanup);
describe("visible run evidence",()=>{
 it("retains per-run events after the global stream window and exposes tool details",()=>{
  const run:any={run_id:"r",status:"completed",driver_active:false,metrics:{model_calls:3,tool_calls:1},run_events:[
   {sequence:1,turn:2,kind:"action_finished",timestamp:"2026-11-07T01:00:00Z",data:{id:"a1",tool:"read_file",success:true}}
  ],observations:[{action_id:"a1",tool:"read_file",success:true,arguments:{path:"pelican.svg"},output:{content:"actual tool return"}}]};
  render(<RunTimeline run={run} events={[]}/>);
  expect(screen.getByText(/第 2 轮 · 工具执行结束/)).toBeTruthy();
  expect(screen.getByText(/"path": "pelican.svg"/)).toBeTruthy();
  expect(screen.getByText(/actual tool return/)).toBeTruthy();
 });
 it("shows failure messages instead of an unexplained wait",()=>{
  const run:any={run_id:"r",status:"waiting_user",driver_active:false,metrics:{},observations:[],run_events:[
   {sequence:1,turn:1,kind:"model_error",timestamp:"2026-11-07T01:00:00Z",data:{error:"输出上限，请修改设置"}}
  ]};
  render(<RunTimeline run={run} events={[]}/>);
  expect(screen.getByText(/模型调用失败/)).toBeTruthy();expect(screen.getByText("输出上限，请修改设置")).toBeTruthy();
 });
 it("renders SVG in an image and keeps executable markup out of the page DOM",()=>{
  const svg='<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><circle r="5"/></svg>';
  const {container}=render(<SvgResult content={svg}/>);
  expect(screen.getByRole("img").getAttribute("src")).toContain("data:image/svg+xml");
  expect(container.querySelector("script")).toBeNull();expect(screen.getByText("下载 SVG")).toBeTruthy();
 });
});
