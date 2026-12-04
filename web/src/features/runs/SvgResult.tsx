import {useState} from "react";

export function svgContent(content:string):string|null{
 const start=content.indexOf("<svg"),end=content.lastIndexOf("</svg>");
 if(start<0||end<start)return null;
 const svg=content.slice(start,end+6);
 const document=new DOMParser().parseFromString(svg,"image/svg+xml");
 if(document.querySelector("parsererror")||document.documentElement.localName!=="svg")return null;
 return svg;
}

export function SvgResult({content}:{content:string}){
 const [copied,setCopied]=useState(false),svg=svgContent(content);
 if(!svg)return <div className="message-content">{content}</div>;
 const url="data:image/svg+xml;charset=utf-8,"+encodeURIComponent(svg);
 return <div className="svg-result"><img src={url} alt="Kong 生成的 SVG 预览"/><div className="svg-actions"><a href={url} download="kong-result.svg">下载 SVG</a><button onClick={()=>{void navigator.clipboard.writeText(svg).then(()=>setCopied(true)).catch(()=>setCopied(false));}}>{copied?"已复制":"复制 SVG"}</button></div><details><summary>查看 SVG 代码</summary><pre>{svg}</pre></details></div>;
}
