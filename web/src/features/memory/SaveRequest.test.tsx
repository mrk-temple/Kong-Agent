import {afterEach,describe,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen} from "@testing-library/react";
import {SaveRequest} from "./SaveRequest";
afterEach(cleanup);
describe("Core save receipts",()=>{
 it("pending confirmation offers review and never displays saved",()=>{
  const review=vi.fn();render(<SaveRequest state={{status:"awaiting_confirmation",message:"尚未保存",draft:{content:"中文回答"}}} busy={false} onReview={review}/>);
  expect(screen.queryByText(/Core 成功回执/)).toBeNull();fireEvent.click(screen.getByRole("button"));expect(review).toHaveBeenCalledOnce();
 });
 it.each(["not_requested","unknown","failed"])("%s never offers automatic replay or claims success",status=>{
  render(<SaveRequest state={{status,message:"真实状态"}} busy={false} onReview={()=>{}}/>);
  expect(screen.queryByRole("button")).toBeNull();expect(screen.queryByText(/Core 成功回执/)).toBeNull();
 });
 it("committed shows the actual record and partial only offers membership recovery",()=>{
  render(<SaveRequest state={{status:"committed",message:"回执",record_id:"record-1",revision:2}} busy={false} onReview={()=>{}}/>);
  expect(screen.getByText(/record-1/)).toBeTruthy();expect(screen.queryByRole("button")).toBeNull();cleanup();
  render(<SaveRequest state={{status:"partial",message:"尚未加入"}} busy={false} onReview={()=>{}}/>);
  expect(screen.getByRole("button",{name:/恢复加入/})).toBeTruthy();expect(screen.queryByText(/Core 成功回执/)).toBeNull();
 });
});
