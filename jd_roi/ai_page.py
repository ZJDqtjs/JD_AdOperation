# -*- coding: utf-8 -*-
"""独立 AI 分析台页面：左侧=每日详细 AI 报告，右侧=可追问的对话框。

三点体验（用户明确要求）：
  1. **思考过程流式展示**：推理型模型会同时吐 `reasoning_content`（思考）与 `content`（回答），
     页面把「思考过程」放进可折叠块里实时滚动，正式回答边生成边显示，用户不空等。
  2. **离开页面不打断**：生成跑在服务端后台线程（`jd_roi/aijobs.py`），
     浏览器只是「挂」在事件流上；切走/刷新/断网都不影响生成。
  3. **回来能续看**：job 事件留在服务端，页面重新挂载即可回放（含已生成的思考与回答）。

页面自包含（内联 CSS/JS），报告区复用 report2._ai_block，保证与 /report 口径一致。
"""
from __future__ import annotations

import json

from . import report2

_AI = report2._e


AI_PAGE_CSS = report2.CSS + report2.UI_CSS + report2.AI_CSS + """
/* ============================================================================
   AI 分析台：与全站同一套奶油 × 珊瑚设计语言。
   深色表面只留给「思考过程 / Agent 执行步骤」——那是产品面板（code-window）的语汇。
   ============================================================================ */
.ailayout{display:grid;grid-template-columns:minmax(0,1fr) 440px;gap:18px;align-items:start}
@media(max-width:1180px){.ailayout{grid-template-columns:1fr}}
.chatcard{position:sticky;top:76px;background:var(--canvas);border:1px solid var(--hair);
  border-radius:var(--r-lg);display:flex;flex-direction:column;
  max-height:calc(100vh - 100px);box-shadow:var(--shadow-soft);overflow:hidden}
.chathd{display:flex;align-items:center;gap:9px;padding:15px 18px;border-bottom:1px solid var(--hair);
  background:var(--soft)}
.chathd h3{margin:0;font-size:15px;font-family:var(--serif);font-weight:400;color:var(--ink);letter-spacing:-.2px}
.chathd .st{font-size:11.5px;color:var(--muted2);margin-left:auto}
.chatlog{flex:1;overflow:auto;padding:16px 18px;min-height:240px}
.msg{margin:0 0 14px;display:flex;flex-direction:column}
.msg .who{font-size:10.5px;letter-spacing:.8px;text-transform:uppercase;color:var(--muted2);
  margin-bottom:5px;font-weight:600}
.msg .bub{border-radius:var(--r-md);padding:11px 14px;font-size:13px;line-height:1.75;white-space:pre-wrap;
  word-break:break-word;border:1px solid var(--hair);background:var(--canvas);color:var(--body)}
.msg.user{align-items:flex-end}
.msg.user .bub{background:var(--surface-card);border-color:var(--hair);color:var(--strong)}
.msg.ai .bub{background:var(--canvas)}
.msg .bub h4{margin:9px 0 4px;font-size:13.5px;color:var(--ink)}
.msg .bub ul{margin:4px 0;padding-left:18px}
.msg .bub code{background:var(--soft);border:1px solid var(--hair);padding:0 5px;border-radius:4px;font-size:12px}
.bub.streaming:empty{display:none}
.bub.streaming::after{content:'▌';color:var(--primary);margin-left:1px;animation:blink 1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
/* 思考过程：深色产品面板（Claude code-window 语汇） */
.think{margin:0 0 9px;border:1px solid var(--dark-elev);border-radius:var(--r-md);background:var(--dark);
  overflow:hidden}
.think>summary{cursor:pointer;font-size:11.5px;color:var(--on-dark-soft);padding:7px 12px;user-select:none;
  list-style:none;font-weight:500;letter-spacing:.3px}
.think>summary::-webkit-details-marker{display:none}
.think>summary:before{content:"▸ ";font-size:10px}
.think[open]>summary:before{content:"▾ "}
.think[open]>summary{color:var(--on-dark);border-bottom:1px solid var(--dark-elev)}
.think .tbody{padding:10px 13px 12px;font-size:11.8px;line-height:1.7;color:var(--on-dark-soft);
  white-space:pre-wrap;word-break:break-word;max-height:240px;overflow:auto;font-family:var(--mono)}
.think .tst{color:var(--muted2);font-weight:400}
/* 生成进度条 */
.thinkingbar{display:flex;align-items:center;gap:9px;font-size:12px;color:var(--primary-a);
  background:var(--surface-card);border:1px solid var(--hair);border-radius:var(--r-sm);padding:8px 12px;margin-bottom:9px}
.thinkingbar .el{margin-left:auto;color:var(--muted);font-size:11.5px;font-variant-numeric:tabular-nums}
.spin{width:12px;height:12px;flex:0 0 12px;border:2px solid var(--primary-dim);border-top-color:var(--primary);
  border-radius:50%;animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
/* 输入区 */
.chatbox{border-top:1px solid var(--hair);padding:12px 14px;background:var(--soft)}
.chatbox textarea{width:100%;min-height:66px;max-height:170px;resize:vertical;border:1px solid var(--hair);
  border-radius:var(--r-sm);padding:10px 12px;font-size:13px;font-family:inherit;line-height:1.65;
  background:var(--canvas);color:var(--ink)}
.chatbox textarea:focus{outline:none;border-color:var(--primary);box-shadow:0 0 0 3px rgba(204,120,92,.15)}
.chatrow{display:flex;align-items:center;gap:8px;margin-top:9px}
.chatrow .hintline{font-size:11.5px;color:var(--muted2);margin-right:auto;line-height:1.5}
.chips{display:flex;flex-wrap:wrap;gap:6px;padding:0 14px 12px;background:var(--soft)}
.chips button{border:1px solid var(--hair);background:var(--canvas);color:var(--muted);border-radius:9999px;
  padding:4px 12px;font-size:12px;cursor:pointer;font-family:inherit;transition:all .15s}
.chips button:hover{background:var(--primary);border-color:var(--primary);color:var(--on-primary)}
.aibig{width:100%;border:none;background:var(--primary);color:var(--on-primary);border-radius:var(--r-sm);
  padding:12px;font-weight:600;font-size:14px;cursor:pointer;font-family:inherit;transition:background .15s}
.aibig:hover{background:var(--primary-a)}
.aibig:disabled{opacity:.55;cursor:default}
.chatempty{color:var(--muted2);font-size:12.8px;line-height:1.95}
/* 生成进度卡片 */
.rptprog{margin:0 0 16px;border:1px solid var(--hair);border-radius:var(--r-lg);background:var(--surface-card);
  padding:14px 16px}
.rptprog .hd{display:flex;align-items:center;gap:9px;font-size:13px;font-weight:600;color:var(--ink)}
.rptprog .hd .el{margin-left:auto;font-weight:400;font-size:11.5px;color:var(--muted)}
.rptprog .pg{font-size:12.3px;color:var(--body);margin-top:6px}
.rptprog .tbody{font-size:11.8px;color:var(--on-dark-soft);white-space:pre-wrap;word-break:break-word;
  max-height:200px;overflow:auto;font-family:var(--mono);margin-top:8px;background:var(--dark);
  border-radius:var(--r-sm);padding:10px 12px}
/* 模式开关 */
.modesw{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--body);margin-bottom:9px}
.modesw label{cursor:pointer;user-select:none;display:flex;align-items:center;gap:6px}
.modesw input{accent-color:var(--primary);width:14px;height:14px}
.modesw .tag{font-size:11px;color:var(--muted2)}
/* Agent 执行步骤 */
.steps{margin:0 0 9px}
.steps-wrap>summary{cursor:pointer;font-size:11.5px;color:var(--muted);list-style:none;
  padding:2px 0;user-select:none}
.steps-wrap>summary::-webkit-details-marker{display:none}
.steps-wrap>summary:before{content:"▸ ";font-size:10px}
.steps-wrap[open]>summary:before{content:"▾ "}
.step{display:flex;gap:8px;align-items:flex-start;font-size:12.2px;line-height:1.65;
  padding:5px 10px;border-radius:var(--r-sm);margin-bottom:4px;background:var(--soft);border:1px solid var(--hair)}
.step .ic{flex:0 0 auto;font-size:12px;line-height:1.65}
.step.tool{background:var(--surface-card);border-color:var(--hair);color:var(--strong)}
.step.plan{background:var(--soft);border-color:var(--hair);color:var(--muted)}
.step.obs{background:#edf5ef;border-color:var(--greenbg);color:var(--body);display:block}
.step.err{background:var(--redbg);border-color:var(--redbg);color:var(--redink)}
.step .nm{font-family:var(--mono);font-weight:600;color:var(--primary-a)}
.step .ar{color:var(--muted);font-family:var(--mono);font-size:11.4px;word-break:break-all}
.step.obs details{margin-top:3px}
.step.obs summary{cursor:pointer;color:var(--greenink);font-size:11.6px;list-style:none}
.step.obs summary::-webkit-details-marker{display:none}
.step.obs pre{margin:5px 0 0;font-size:11.3px;white-space:pre-wrap;word-break:break-word;
  max-height:190px;overflow:auto;color:var(--on-dark-soft);background:var(--dark);border-radius:var(--r-sm);
  padding:9px 11px;font-family:var(--mono)}
.agenthint{font-size:11.5px;color:var(--amberink);background:var(--amberbg);border:1px solid var(--amber);
  border-radius:var(--r-sm);padding:7px 11px;margin-bottom:9px;line-height:1.7}
.jumpbtn{position:absolute;right:16px;bottom:130px;z-index:6;border:1px solid var(--primary);
  background:var(--canvas);color:var(--primary);border-radius:9999px;padding:5px 14px;font-size:12px;
  cursor:pointer;font-family:inherit;font-weight:500;box-shadow:var(--shadow-soft)}
.jumpbtn:hover{background:var(--primary);color:var(--on-primary)}
/* ============================================================================
   今日调计划：先看清「哪个计划 / 做什么 / 动多少」，细节点开再看。
   折叠时每行只有两小行，避免一屏堆满长文；已核对（先观察 / 已止血）单独一条。
   ============================================================================ */
.dpr{margin:0 0 16px;border:1px solid var(--hair);border-radius:var(--r-lg);
  background:var(--canvas);box-shadow:var(--shadow-soft);overflow:hidden}
.dpr-hd{display:flex;align-items:center;gap:9px;padding:12px 16px;background:var(--surface-card);
  border-bottom:1px solid var(--hair);flex-wrap:wrap}
.dpr-hd h3{margin:0;font-size:15px;font-family:var(--serif);font-weight:600;color:var(--ink);letter-spacing:-.2px}
.dpr-hd .sub{font-size:11.5px;color:var(--muted2)}
.dpr-hd .grow{flex:1;min-width:4px}
.dpr-btn{border:1px solid var(--hair);background:var(--canvas);color:var(--body);border-radius:9999px;
  padding:4px 12px;font-size:11.5px;cursor:pointer;font-family:inherit;white-space:nowrap}
.dpr-btn:hover{border-color:var(--primary);color:var(--primary)}
.dpr-btn:disabled{opacity:.55;cursor:default}
.dpr-kpis{display:flex;flex-wrap:wrap;gap:6px;padding:11px 16px 0}
.dpr-kpi{display:inline-flex;align-items:baseline;gap:5px;background:var(--soft);border:1px solid var(--hair);
  border-radius:9999px;padding:3px 10px;font-size:11.5px;color:var(--muted);line-height:1.5}
.dpr-kpi b{font-size:12.5px;color:var(--ink);font-variant-numeric:tabular-nums}
.dpr-kpi.bad b{color:var(--redink)}
.dpr-kpi.good b{color:var(--greenink)}
.dpr-sum{margin:10px 16px 0;padding:8px 12px;border-left:3px solid var(--primary);
  background:var(--soft);border-radius:0 var(--r-sm) var(--r-sm) 0;font-size:12.5px;line-height:1.75;color:var(--body)}
.dpr-sum b{color:var(--ink)}
.dpr-sec{display:flex;align-items:center;gap:7px;padding:12px 16px 6px;font-size:11.5px;
  font-weight:600;color:var(--muted);letter-spacing:.4px}
.dpr-sec .n{font-weight:400;color:var(--muted2)}
.dpr-sec .hint{font-weight:400;color:var(--muted2);margin-left:auto;letter-spacing:0}
.dpr-list{padding:0 12px}
.dpr-row{border:1px solid var(--hair);border-radius:var(--r-sm);background:var(--surface-card);
  margin-bottom:6px;transition:border-color .15s,box-shadow .15s}
.dpr-row:hover{border-color:var(--primary-dim)}
.dpr-row[open]{border-color:var(--primary-dim);box-shadow:0 1px 6px rgba(204,120,92,.08)}
.dpr-row>summary{display:block;padding:8px 11px 7px;cursor:pointer;list-style:none;user-select:none}
.dpr-row>summary::-webkit-details-marker{display:none}
.dpr-l1{display:flex;align-items:center;gap:8px;min-width:0}
.dpr-pri{flex:0 0 auto;font-size:10.5px;font-weight:700;letter-spacing:.4px;padding:2px 7px;border-radius:4px;
  line-height:1.5}
.dpr-pri.p0{background:var(--redbg);color:var(--redink)}
.dpr-pri.p1{background:var(--amberbg);color:var(--amberink)}
.dpr-pri.p2{background:var(--soft);color:var(--muted)}
.dpr-name{font-size:14.5px;font-weight:600;color:var(--ink);line-height:1.4;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:80px}
.dpr-meta{flex:0 0 auto;font-size:11px;color:var(--muted2);font-variant-numeric:tabular-nums;white-space:nowrap}
.dpr-act{flex:0 0 auto;font-size:11.5px;font-weight:600;padding:2px 9px;border-radius:9999px;
  background:var(--soft);color:var(--primary-a);border:1px solid var(--hair);white-space:nowrap}
.dpr-l2{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:5px;padding-left:2px}
.dpr-prm{display:inline-block;font-size:11px;background:var(--soft);border:1px solid var(--hair);
  border-radius:4px;padding:1px 6px;color:var(--ink);font-family:var(--mono);line-height:1.6}
.dpr-ev{font-size:11.6px;color:var(--muted);line-height:1.6;flex:1 1 100%;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dpr-row[open] .dpr-ev{white-space:normal}
.dpr-body{padding:9px 11px 10px;border-top:1px dashed var(--hair);font-size:12px;line-height:1.75;color:var(--body)}
.dpr-body div+div{margin-top:3px}
.dpr-body .k{color:var(--muted2)}
.dpr-body .tgt{display:inline-block;background:var(--soft);border:1px solid var(--hair);border-radius:4px;
  padding:0 6px;font-family:var(--mono);font-size:11.3px;color:var(--body)}
.dpr-more{margin:1px 4px 9px}
.dpr-more>summary{cursor:pointer;font-size:12px;color:var(--primary);list-style:none;padding:4px 2px}
.dpr-more>summary::-webkit-details-marker{display:none}
.dpr-more>summary:before{content:"▸ "}
.dpr-more[open]>summary:before{content:"▾ "}
.dpr-skip{padding:0 16px 10px;font-size:11.8px;line-height:1.9;color:var(--muted)}
.dpr-skip .row{margin-top:3px}
.dpr-skip b{color:var(--ink);font-weight:600}
.dpr-skip .tag{display:inline-block;background:var(--soft);border:1px solid var(--hair);border-radius:9999px;
  padding:1px 9px;margin:2px 4px 2px 0;font-size:11px;color:var(--body);line-height:1.65}
.dpr-skip .tag i{font-style:normal;color:var(--muted2)}
.dpr-skip details{margin-top:2px}
.dpr-skip details>summary{cursor:pointer;font-size:11.5px;color:var(--muted2);list-style:none}
.dpr-skip details>summary::-webkit-details-marker{display:none}
.dpr-notes{margin:0 16px 11px;font-size:11.8px}
.dpr-notes>summary{cursor:pointer;color:var(--amberink);list-style:none}
.dpr-notes>summary::-webkit-details-marker{display:none}
.dpr-notes>summary:before{content:"▸ "}
.dpr-notes[open]>summary:before{content:"▾ "}
.dpr-notes .bd{margin-top:5px;background:var(--amberbg);border:1px solid var(--amber);border-radius:var(--r-sm);
  padding:7px 10px;line-height:1.75;color:var(--amberink)}
.dpr-foot{padding:2px 16px 11px;font-size:11.5px;color:var(--muted2);line-height:1.7}
.chips-more{padding:0 14px 10px;background:var(--soft)}
.chips-more>summary{cursor:pointer;font-size:11.5px;color:var(--muted);list-style:none;padding:2px 0;user-select:none}
.chips-more>summary::-webkit-details-marker{display:none}
.chips-more>summary:before{content:"▸ "}
.chips-more[open]>summary:before{content:"▾ "}
.chips-more .cl{display:flex;flex-direction:column;gap:4px;margin-top:4px}
.chips-more .cl button{text-align:left;border:1px solid var(--hair);background:var(--canvas);color:var(--muted);
  border-radius:var(--r-sm);padding:5px 9px;font-size:11.5px;cursor:pointer;font-family:inherit;line-height:1.5}
.chips-more .cl button:hover{background:var(--primary);border-color:var(--primary);color:var(--on-primary)}
"""


CHAT_JS = r"""
var CHAT_API = '/api/ai/chat';
var STREAM_API = '/api/ai/stream';
var es = null;               // 当前 SSE 连接
var curJob = null;           // 当前对话 job id
var elThink = null, elThinkBody = null, elBub = null, elBar = null, elSteps = null;
var curReasoning = '', curContent = '', curSteps = [];
var AGENT_MODE = false;
var timerId = null, tStart = 0, thinkTouched = false;

function agentUrl(){ return AGENT_MODE ? '/api/ai/agent' : '/api/ai/chat'; }
function setAgent(v){
  AGENT_MODE = !!v;
  try{ localStorage.setItem('aiAgentMode', AGENT_MODE?'1':'0'); }catch(e){}
  var h=document.getElementById('agenthint');
  if(h) h.style.display = AGENT_MODE ? '' : 'none';
  var t=document.getElementById('modetag');
  if(t) t.textContent = AGENT_MODE ? '（能查数据 / 抓数 / 写并跑脚本）' : '（基于当前区间数据问答）';
}
function toggleAgent(cb){ setAgent(cb.checked); }

/* ---------------- 粘底滚动：用户往上翻时**不许**被拽回去 ----------------
   做法：给可滚动容器绑定「是否贴底」标记；新内容到达时，
   只有它本来就在底部（或显式 force）才自动滚到底。 */
function bindStick(el, onchange){
  if(!el || el.__bound) return el;
  el.__bound = true; el.__stick = true;
  el.addEventListener('scroll', function(){
    el.__stick = (el.scrollHeight - el.scrollTop - el.clientHeight) <= 28;
    if(onchange) onchange(el.__stick);
  });
  return el;
}
function stickScroll(el, force){
  if(!el) return;
  if(force || el.__stick !== false) el.scrollTop = el.scrollHeight;
}
function chatLog(){ return document.getElementById('chatlog'); }
function toggleJump(){
  var b = document.getElementById('jumpBtn'); if(!b) return;
  var log = chatLog();
  var off = log && log.__stick === false;
  b.style.display = off ? 'block' : 'none';
}
function jumpBottom(){
  var log = chatLog(); if(!log) return;
  log.scrollTop = log.scrollHeight; log.__stick = true; toggleJump();
}

function esc(s){return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function mdInline(s){
  s = esc(s);
  s = s.replace(/`([^`]+)`/g,'<code>$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g,'<b>$1</b>');
  return s;
}
function mdBlock(txt){
  var lines = (txt||'').split(/\r?\n/); var out=[]; var list=null;
  function closeList(){ if(list){ out.push('</ul>'); list=null; } }
  for(var i=0;i<lines.length;i++){
    var ln = lines[i];
    var h = ln.match(/^\s*#{1,6}\s+(.*)$/);
    if(h){ closeList(); out.push('<h4>'+mdInline(h[1])+'</h4>'); continue; }
    var li = ln.match(/^\s*(?:[-*]|\d+[.)])\s+(.*)$/);
    if(li){ if(!list){ out.push('<ul>'); list=true; } out.push('<li>'+mdInline(li[1])+'</li>'); continue; }
    if(!ln.trim()){ closeList(); continue; }
    closeList(); out.push('<div>'+mdInline(ln)+'</div>');
  }
  closeList();
  return out.join('');
}
function chatKey(){ return 'aiChat|'+CHAT_START+'|'+CHAT_END+'|'+CHAT_KEYS; }
function jobKey(){ return 'aiChatJob|'+CHAT_START+'|'+CHAT_END+'|'+CHAT_KEYS; }
function loadChat(){ try{ return JSON.parse(localStorage.getItem(chatKey())||'[]'); }catch(e){ return []; } }
function saveChat(a){ try{ localStorage.setItem(chatKey(), JSON.stringify(a.slice(-40))); }catch(e){} }
function saveJob(o){ try{ if(o) localStorage.setItem(jobKey(), JSON.stringify(o)); else localStorage.removeItem(jobKey()); }catch(e){} }
function loadJob(){ try{ return JSON.parse(localStorage.getItem(jobKey())||'null'); }catch(e){ return null; } }

function stepHTML(s){
  if(s.t==='plan') return '<div class="step plan"><span class="ic">💭</span><span>'+esc(s.text)+'</span></div>';
  if(s.t==='tool') return '<div class="step tool"><span class="ic">🛠</span><span>调用 <span class="nm">'
      + esc(s.name)+'</span> <span class="ar">'+esc(s.args||'')+'</span></span></div>';
  if(s.t==='obs') return '<div class="step obs '+(s.ok?'':'err')+'"><span class="ic">'+(s.ok?'📥':'⚠️')+'</span>'
      + '<span>'+esc(s.name)+' 返回'+(s.ms!=null?('（'+s.ms+'ms）'):'')
      + '<details><summary>查看结果（'+(s.summary||'').length+' 字）</summary><pre>'+esc(s.summary)+'</pre></details></span></div>';
  return '';
}
function msgHTML(m){
  var cls = m.role==='user' ? 'user' : 'ai';
  var h = '<div class="msg '+cls+'"><div class="who">'+(m.role==='user'?'我':'AI')+'</div>';
  if(m.role!=='user' && m.steps && m.steps.length){
    h += '<details class="steps-wrap" style="margin:0 0 7px"><summary>'
       + '🛠 执行过程（'+m.steps.length+' 步）</summary><div class="steps" style="margin-top:5px">'
       + m.steps.map(stepHTML).join('') + '</div></details>';
  }
  if(m.role!=='user' && m.reasoning){
    h += '<details class="think"><summary>🧠 思考过程 <span class="tst">'+m.reasoning.length+' 字</span></summary>'
       + '<div class="tbody">'+esc(m.reasoning)+'</div></details>';
  }
  h += '<div class="bub">'+(m.role==='user'? esc(m.content) : mdBlock(m.content))+'</div></div>';
  return h;
}
function renderChat(force){
  var log=document.getElementById('chatlog'); var arr=loadChat();
  var wasStick = (log.__stick !== false), keepTop = log.scrollTop;
  elThink=elThinkBody=elBub=null; elSteps=null;
  bindStick(log, toggleJump);
  if(!arr.length){
    log.innerHTML='<div class="chatempty">就当前区间向 AI 追问，例如：<br>'
      + '· 定向人群（DMP 人群包）到底要不要做？先怎么做？<br>'
      + '· 哪些地域该屏蔽、哪些该加价？<br>'
      + '· 行业大盘里本店和行业的 CTR/转化率差在哪？<br>'
      + '· 这周只改三件事，先改哪三件？</div>';
    log.__stick = true; toggleJump(); return;
  }
  log.innerHTML = arr.map(msgHTML).join('');
  var goBottom = (force === undefined) ? wasStick : !!force;
  if(goBottom) log.scrollTop = log.scrollHeight; else log.scrollTop = keepTop;
  log.__stick = goBottom;
  toggleJump();
}
function pushMsg(role, content, reasoning, steps){
  var a=loadChat(); a.push({role:role,content:content,reasoning:reasoning||'',steps:steps||[]}); saveChat(a);
}

function setBusy(b){
  var btn=document.getElementById('chatSend');
  if(btn){ btn.disabled=b; btn.textContent=b?'生成中…':'发送'; }
  if(!b && elBar){ elBar.remove(); elBar=null; if(timerId){clearInterval(timerId);timerId=null;} }
}
function setStatus(t){ var el=document.getElementById('chatst'); if(el) el.textContent=t; }

function startThinkingBar(){
  var log=document.getElementById('chatlog');
  if(elBar) elBar.remove();
  elBar=document.createElement('div');
  elBar.className='thinkingbar';
  elBar.innerHTML='<span class="spin"></span><span id="tbTxt">AI 正在思考…</span><span class="el" id="tbEl">0s</span>';
  log.appendChild(elBar);
  tStart=Date.now();
  if(timerId) clearInterval(timerId);
  timerId=setInterval(function(){
    var e=document.getElementById('tbEl'); if(e) e.textContent=Math.round((Date.now()-tStart)/1000)+'s';
  },500);
  bindStick(log, toggleJump); stickScroll(log, true);
}
function setBarText(t){ var el=document.getElementById('tbTxt'); if(el) el.textContent=t; }

function beginStreamMsg(){
  var log=document.getElementById('chatlog');
  var wrap=document.createElement('div'); wrap.className='msg ai';
  wrap.innerHTML='<div class="who">AI</div>'
    + '<div class="steps"></div>'
    + '<details class="think" open><summary>🧠 思考过程 <span class="tst"></span></summary>'
    + '<div class="tbody"></div></details>'
    + '<div class="bub streaming"></div>';
  log.appendChild(wrap);
  elSteps=wrap.querySelector('.steps');
  elThink=wrap.querySelector('.think');
  elThinkBody=wrap.querySelector('.think .tbody');
  elBub=wrap.querySelector('.bub');
  elThink.querySelector('summary').addEventListener('click',function(){ thinkTouched=true; });
  bindStick(elThinkBody);
  curReasoning=''; curContent=''; curSteps=[];
  bindStick(log, toggleJump); stickScroll(log, true);
}
function addStep(s){
  curSteps.push(s);
  if(!elSteps) return;
  var d=document.createElement('div');
  d.innerHTML=stepHTML(s);
  elSteps.appendChild(d.firstChild);
  stickScroll(chatLog());
}
function paintChunk(){
  if(elThinkBody){
    elThinkBody.textContent = curReasoning;
    var c=elThink.querySelector('.tst'); if(c) c.textContent = curReasoning.length+' 字';
    stickScroll(elThinkBody);          // 思考框也只在你自己没往上翻时才跟到底
  }
  if(elBub) elBub.innerHTML = mdBlock(curContent);
  stickScroll(chatLog());               // ← 关键：不再无条件拽到底部
}
/* 分片很密（一次生成常有几百片），按帧合并重绘，滑动更跟手 */
var _paintPending = false;
function paintSoon(){
  if(_paintPending) return;
  _paintPending = true;
  (window.requestAnimationFrame || function(f){ setTimeout(f, 16); })(function(){
    _paintPending = false; paintChunk();
  });
}

/* 挂载事件流：断开不影响服务端生成；重挂从 0 回放，重建完整内容。 */
function attach(jobId){
  if(es){ es.close(); es=null; }
  curJob = jobId;
  es = new EventSource(STREAM_API + '?job=' + encodeURIComponent(jobId) + '&after=0');
  es.addEventListener('phase', function(ev){
    var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    setBarText(d.t||'处理中…');
  });
  es.addEventListener('reset', function(){ curReasoning=''; curContent=''; paintChunk(); });
  es.addEventListener('plan', function(ev){
    var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    var p={}; try{ p=JSON.parse(d.t||'{}'); }catch(e){}
    addStep({t:'plan', text: p.thought || d.t || ''});
  });
  es.addEventListener('tool', function(ev){
    var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    var p={}; try{ p=JSON.parse(d.t||'{}'); }catch(e){}
    var args=''; try{ args=JSON.stringify(p.args||{}); }catch(e){}
    addStep({t:'tool', name:p.name||'', args:args});
  });
  es.addEventListener('obs', function(ev){
    var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    var p={}; try{ p=JSON.parse(d.t||'{}'); }catch(e){}
    addStep({t:'obs', name:p.name||'', ok:p.ok!==false, ms:p.ms, summary:p.summary||''});
  });
  es.addEventListener('reasoning', function(ev){
    var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    curReasoning += (d.t||''); paintSoon();
  });
  es.addEventListener('content', function(ev){
    var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    curContent += (d.t||'');
    if(curContent && elThink && elThink.open && !thinkTouched) elThink.open=false;   // 出正文后自动收起思考
    paintSoon();
  });
  es.addEventListener('error', function(ev){
    var d = {}; try{ d=JSON.parse(ev.data||'{}'); }catch(e){}
    curContent += '\n\n[生成失败] ' + (d.t || '未知错误');
    paintChunk(); closeStream(true);
  });
  es.addEventListener('done', function(){ closeStream(false); });
  es.addEventListener('state', function(ev){
    var d={}; try{ d=JSON.parse(ev.data||'{}'); }catch(e){}
    if(d.status && d.status!=='running') closeStream(false);
  });
  es.onerror = function(){
    // 探测任务是否还在（服务重启/过期会消失）；短暂网络抖动由 EventSource 自动重连
    fetch('/api/ai/jobs').then(function(r){return r.json();}).then(function(j){
      var found=(j.jobs||[]).some(function(x){return x.id===jobId;});
      if(!found && es){ curContent += '\n\n[连接中断] 任务已结束或服务重启，请重新提问。'; paintChunk(); closeStream(true); }
    }).catch(function(){});
  };
}
function closeStream(isErr){
  if(es){ es.close(); es=null; }
  var txt = curContent || (isErr ? '(生成失败)' : '(无内容返回)');
  var a=loadChat();
  if(a.length && a[a.length-1].role==='assistant' && !a[a.length-1].content){
    a[a.length-1].content = txt; a[a.length-1].reasoning = curReasoning;
    a[a.length-1].steps = curSteps; saveChat(a);
  } else {
    pushMsg('assistant', txt, curReasoning, curSteps);
  }
  curJob=null; saveJob(null); setBusy(false); setStatus('Ctrl/⌘+Enter 发送'); renderChat();
}

function askAi(q){
  if(curJob) return;                        // 有正在跑的生成，等它完（或点「停止」）
  q = (q!==undefined && q!==null) ? q : document.getElementById('chatq').value.trim();
  if(!q) return;
  var hist = loadChat().slice(-8).map(function(m){ return {role:m.role, content:m.content}; });
  pushMsg('user', q);
  document.getElementById('chatq').value='';
  if(elBar) elBar.remove();
  setBusy(true); setStatus(AGENT_MODE ? 'Agent 执行中，可离开页面' : '生成中，可离开页面');
  startThinkingBar();
  beginStreamMsg();
  var body = AGENT_MODE
    ? JSON.stringify({start:CHAT_START,end:CHAT_END,accounts:CHAT_KEYS,task:q})
    : JSON.stringify({start:CHAT_START,end:CHAT_END,accounts:CHAT_KEYS,question:q,history:hist});
  fetch(agentUrl(),{method:'POST',headers:{'Content-Type':'application/json'},body:body})
   .then(function(r){ return r.json(); })
   .then(function(j){
     if(!j.ok){ setBarText('失败：'+(j.error||'未知')); elBub.innerHTML='<b>请求失败：</b>'+esc(j.error||'未知'); elBub.classList.remove('streaming'); setBusy(false); return; }
     saveJob({jobId:j.jobId});
     attach(j.jobId);
   })
   .catch(function(e){ setBarText('请求失败'); elBub.textContent='请求失败：'+e; elBub.classList.remove('streaming'); setBusy(false); });
}
function stopChat(){ if(es){ es.close(); es=null; } curJob=null; saveJob(null); setBusy(false); }
function clearChat(){ if(curJob) return; try{ localStorage.removeItem(chatKey()); }catch(e){} renderChat(); }
function chatKeydown(e){ if(e.key==='Enter' && (e.ctrlKey||e.metaKey)){ e.preventDefault(); askAi(); } }

/* ---------------- 报告生成过程中的思考流 ---------------- */
var rptJob=null, rptEs=null, rptBody=null, rptTxt=null, rptEl=null, rptTimer=null, rptStart=0;
function rptPanel(){
  var box=document.getElementById('rptprog');
  box.style.display='';
  box.innerHTML='<div class="hd"><span class="spin"></span><span id="rptHdTxt">正在生成 AI 报告…</span>'
    + '<span class="el" id="rptEl">0s</span></div>'
    + '<div class="pg" id="rptPg">准备中…</div>'
    + '<div class="tbody" id="rptBody"></div>';
  rptBody=document.getElementById('rptBody'); rptTxt=document.getElementById('rptPg'); rptEl=document.getElementById('rptEl');
  bindStick(rptBody);
  rptStart=Date.now();
  if(rptTimer) clearInterval(rptTimer);
  rptTimer=setInterval(function(){ if(rptEl) rptEl.textContent=Math.round((Date.now()-rptStart)/1000)+'s'; },1000);
}
function rptAttach(jobId){
  rptJob=jobId; try{ localStorage.setItem('aiReportJob', JSON.stringify({jobId:jobId})); }catch(e){}
  rptPanel();
  if(rptEs) rptEs.close();
  rptEs=new EventSource(STREAM_API+'?job='+encodeURIComponent(jobId)+'&after=0');
  rptEs.addEventListener('phase', function(ev){ var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){} if(rptTxt) rptTxt.textContent=d.t||''; });
  rptEs.addEventListener('reset', function(){ if(rptBody) rptBody.textContent=''; });
  rptEs.addEventListener('reasoning', function(ev){ var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    if(rptBody){ rptBody.textContent += (d.t||''); stickScroll(rptBody); } });
  rptEs.addEventListener('done', function(){ rptDone(false); });
  rptEs.addEventListener('error', function(ev){ var d={}; try{d=JSON.parse(ev.data||'{}');}catch(e){}
    if(rptTxt) rptTxt.textContent='生成失败：'+(d.t||'未知'); rptDone(true); });
  rptEs.onerror=function(){ fetch('/api/ai/jobs').then(function(r){return r.json();}).then(function(j){
    var f=(j.jobs||[]).some(function(x){return x.id===jobId;}); if(!f) rptDone(true); }).catch(function(){}); };
}
function rptDone(isErr){
  if(rptEs){ rptEs.close(); rptEs=null; }
  if(rptTimer){ clearInterval(rptTimer); rptTimer=null; }
  try{ localStorage.removeItem('aiReportJob'); }catch(e){}
  if(!isErr){
    var box=document.getElementById('rptprog');
    if(box) box.innerHTML='<div class="hd">✅ 生成完成，正在刷新报告…</div>';
    setTimeout(function(){ location.reload(); }, 700);
  }
}
function genAiTop(btn, start, end, keys){
  if(btn.disabled) return;
  btn.disabled=true; var old=btn.textContent; btn.textContent='生成中…';
  var qs='start='+encodeURIComponent(start)+'&end='+encodeURIComponent(end)+'&accounts='+encodeURIComponent(keys);
  rptPanel();
  fetch('/api/ai/run?'+qs,{method:'POST'}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok){ btn.disabled=false; btn.textContent=old; rptDone(true); alert('生成失败：'+(j.error||'未知')); return; }
    if(j.jobId){ rptAttach(j.jobId); }
    else { setTimeout(function(){ location.reload(); }, 1000); }
  }).catch(function(e){ btn.disabled=false; btn.textContent=old; rptDone(true); alert('请求失败：'+e); });
}

function statTick(){
  fetch('/api/ai/status').then(function(r){return r.json();}).then(function(s){
    var el=document.getElementById('aistat'); if(!el) return;
    el.textContent = s.running ? '正在生成报告…' : (s.error? ('上次失败：'+s.error) : '就绪');
  }).catch(function(){});
}
/* 重新生成「今日 AI 调计划」：后台跑 1~2 分钟，完成后刷新页面 */
function regenDaily(btn){
  if(btn.disabled) return;
  btn.disabled=true; var old=btn.textContent; btn.textContent='生成中…';
  var tip=document.getElementById('dailyAiTip'); if(tip) tip.textContent='后台生成中…';
  var qs='start='+encodeURIComponent(CHAT_START)+'&end='+encodeURIComponent(CHAT_END)
        +'&accounts='+encodeURIComponent(CHAT_KEYS);
  fetch('/api/daily-review/ai?'+qs,{method:'POST'}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok){ btn.disabled=false; btn.textContent=old; if(tip) tip.textContent='失败：'+(j.error||'未知'); return; }
    var n=0, tm=setInterval(function(){
      n++;
      fetch('/api/daily-review/ai/status').then(function(r){return r.json();}).then(function(st){
        if(st.running) return;
        clearInterval(tm);
        if(st.error){ btn.disabled=false; btn.textContent=old; if(tip) tip.textContent='失败：'+st.error; }
        else { if(tip) tip.textContent='生成完成，正在刷新…'; setTimeout(function(){ location.reload(); }, 500); }
      }).catch(function(){});
      if(n>40){ clearInterval(tm); btn.disabled=false; btn.textContent=old; if(tip) tip.textContent='仍在生成，稍后刷新页面查看'; }
    }, 5000);
  }).catch(function(e){ btn.disabled=false; btn.textContent=old; if(tip) tip.textContent='请求失败：'+e; });
}
function bootstrap(){
  // 0) 恢复「自主执行」开关
  try{ AGENT_MODE = localStorage.getItem('aiAgentMode')==='1'; }catch(e){}
  setAgent(AGENT_MODE);
  var cb=document.getElementById('agentSw'); if(cb) cb.checked = AGENT_MODE;
  // 1) 回到页面：若上次有未看完的追问，重新挂载回放（服务端 job 还在）
  var j=loadJob();
  if(j && j.jobId){ setStatus('恢复上次的生成…'); setBusy(true); startThinkingBar(); beginStreamMsg(); attach(j.jobId); }
  else { renderChat(); }
  // 2) 报告生成中的思考流（本页发起，或别的标签页发起）
  try{ var rj=JSON.parse(localStorage.getItem('aiReportJob')||'null');
       if(rj && rj.jobId){ rptAttach(rj.jobId); } }catch(e){}
  statTick(); setInterval(statTick, 8000);
}
document.addEventListener('DOMContentLoaded', bootstrap);
"""

_QUICK_MAIN = ["今天先调哪几个计划？按 P0 顺序说",
               "把 P0 动作写成可直接执行的参数（预算/目标ROI/否定词）",
               "哪些计划 CPA 已经超过单均毛利（每单净亏）？先怎么办",
               "为什么这几个计划先观察不动？"]
_QUICK_MORE = ["定向人群（DMP 人群包）要不要做？先怎么做？",
               "哪些地域该屏蔽、哪些该加价？",
               "行业大盘里本店 CTR/转化率和行业差多少？先改什么？",
               "行业热词和飙升词有哪些本店还没投？怎么加词测试？",
               "昨天哪几个时段在烧钱？分时折扣怎么设？",
               "这周只改三件事，先改哪三件？",
               "拉新和收割的计划结构平衡吗？",
               "哪些词该否定、哪些该提价？",
               "看看 10 月这几天缺哪些数据，缺的直接抓一下",
               "把近 20 天的日花费和 ROI 导出成 CSV（自己写脚本跑）",
               "对比两个账号近 7 天的地域投产差异，写个小脚本算并给出结论"]


_PR_CLS = {"P0": "bad", "P1": "warn", "P2": "info", "高": "bad", "中": "warn", "低": "info"}


def _fmt_params(p) -> str:
    """把动作参数渲染成紧凑标签（模型可能给 dict 或一句话）。"""
    if not p:
        return ""
    if isinstance(p, str):
        return f'<span class="dpr-prm">{_AI(p)}</span>'
    keys = {
        "budget_pct": lambda v: f"预算 {int(v):+d}%",
        "budget_new": lambda v: f"预算→¥{v}",
        "target_roi": lambda v: f"目标ROI {v}",
        "bid_pct": lambda v: f"出价 {int(v):+d}%",
        "skuId": lambda v: f"SKU {v}",
        "match": lambda v: "精确匹配" if str(v) == "exact" else str(v),
        "mode": lambda v: str(v),
        "days": lambda v: f"观察 {v} 天",
    }
    out = []
    for k, v in p.items():
        if v is None or v == "" or k == "note":
            continue
        fn = keys.get(k)
        val = fn(v) if fn else (f"{'、'.join(map(str, v))}" if isinstance(v, list) else str(v))
        out.append(f'<span class="dpr-prm">{_AI(val)}</span>')
    if p.get("note"):
        out.append(f'<span class="dpr-prm">{_AI(p["note"])}</span>')
    return "".join(out)


def _canon_plan(review: dict, x: dict):
    """把 AI/规则的动作对回规则层的计划行（取最新计划名、账号、类型、ID）。"""
    plans = review.get("plans") or []
    by_id = {str(p.get("campaignId")): p for p in plans if p.get("campaignId")}
    cid = str(x.get("campaignId") or "")
    p = by_id.get(cid)
    if p is None and x.get("skuId"):
        sku = str(x.get("skuId"))
        ra = next((a for a in (review.get("actions") or [])
                   if str(a.get("skuId") or "") == sku), None)
        if ra:
            p = by_id.get(str(ra.get("campaignId") or ""))
    if p is None:
        nm = str(x.get("name") or x.get("planName") or "")
        if nm:
            p = next((q for q in plans if q.get("name") == nm), None)
            if p is None:
                p = next((q for q in plans
                          if nm and ((q.get("name") or "") in nm or nm in (q.get("name") or ""))), None)
    return p


def _action_row(review: dict, x: dict) -> str:
    """一条待确认动作（折叠行）：

    第一行：优先级 + **计划名**（醒目）+ 计划ID/账号/类型 + 动作
    第二行：参数标签 + 证据一行（超长省略，点开后展开全文）
    点开：对象(SKU/词) + 依据 + 预期
    """
    pr = str(x.get("priority") or "P1")
    pcls = {"P0": "p0", "P1": "p1"}.get(pr, "p2")
    p = _canon_plan(review, x)
    if p:
        name = str(p.get("name") or "")
        cid = str(p.get("campaignId") or "")
        acct = str(p.get("accountLabel") or "")
        ptype = str(p.get("type") or "")
    else:
        name = str(x.get("name") or x.get("planName") or x.get("target") or "—")
        cid = str(x.get("campaignId") or "")
        acct = str(x.get("accountLabel") or "")
        ptype = ""
    meta = " · ".join(b for b in (cid, acct, ptype) if b)
    act = str(x.get("action") or "")
    prm = _fmt_params(x.get("params"))
    evidence = str(x.get("evidence") or "")
    why = str(x.get("why") or x.get("reason") or "")
    exp = str(x.get("expected") or "")
    # 对象：商品/关键词动作把 SKU 名称也带出来
    tgt = ""
    tt = str(x.get("targetType") or "")
    tv = str(x.get("target") or "")
    sku_id = str(x.get("skuId") or "")
    if sku_id:
        sku_nm = next((s.get("name") for s in (review.get("skus") or [])
                       if str(s.get("skuId")) == sku_id), "")
        tgt = f"SKU {sku_id}" + (f" · {sku_nm}" if sku_nm else "")
    elif tt in ("商品", "关键词") and tv and tv != name:
        tgt = tv
    body = []
    if len(name) > 22:
        body.append(f'<div><span class="k">计划全名：</span>{_AI(name)}</div>')
    if tgt:
        body.append(f'<div><span class="k">对象：</span><span class="tgt">{_AI(tgt)}</span></div>')
    if why:
        body.append(f'<div><span class="k">依据：</span>{_AI(why)}</div>')
    if exp:
        body.append(f'<div><span class="k">预期：</span>{_AI(exp)}</div>')
    l2 = prm + (f'<span class="dpr-ev">{_AI(evidence)}</span>' if evidence else "")
    return (f'<details class="dpr-row"><summary>'
            f'<div class="dpr-l1"><span class="dpr-pri {pcls}">{_AI(pr)}</span>'
            f'<span class="dpr-name" title="{_AI(name)}">{_AI(name)}</span>'
            f'<span class="dpr-meta">{_AI(meta)}</span>'
            f'<span class="dpr-act">{_AI(act)}</span></div>'
            + (f'<div class="dpr-l2">{l2}</div>' if l2 else "")
            + '</summary>'
            + (f'<div class="dpr-body">{"".join(body)}</div>' if body else "")
            + '</details>')


def _skip_tags(items: list, reason_key: str = "reason", limit: int = 4) -> str:
    """先观察/已止血的紧凑标签：名称 + 一句原因（短的）。"""
    out = []
    for it in items[:limit]:
        nm = str(it.get("planName") or "")
        rs = str(it.get(reason_key) or "").split("，先观察")[0]
        out.append(f'<span class="tag">{_AI(nm)} <i>{_AI(rs)}</i></span>')
    return "".join(out)


def _skip_block(review: dict) -> str:
    """已核对：先观察（刚调过） / 已止血（暂停·无花费）——一条一行的紧凑条。"""
    hold = [h for h in (review.get("hold") or []) if isinstance(h, dict)]
    stopped = [x for x in (review.get("stopped") or []) if isinstance(x, dict)]
    if not hold and not stopped:
        return ""
    rows = []
    if hold:
        more = ""
        if len(hold) > 4:
            more = (f'<details><summary>看全部 {len(hold)} 个先观察计划</summary>'
                    + "".join(
                        f'<span class="tag">{_AI(str(h.get("planName") or ""))} '
                        f'<i>{_AI(str(h.get("reason") or ""))}</i></span>' for h in hold)
                    + '</details>')
        rows.append('<div class="row"><b>已核对 · 先观察 ' + str(len(hold)) + ' 个</b>'
                    '（近 3 天人工调过，先跑满 3 天不重复下动作）<br>'
                    + _skip_tags(hold) + more + '</div>')
    if stopped:
        more = ""
        if len(stopped) > 4:
            more = (f'<details><summary>看全部 {len(stopped)} 个已止血计划</summary>'
                    + "".join(
                        f'<span class="tag">{_AI(str(x.get("planName") or ""))} '
                        f'<i>{_AI(str(x.get("reason") or ""))}</i></span>' for x in stopped)
                    + '</details>')
        rows.append('<div class="row"><b>已核对 · 已止血/已暂停 ' + str(len(stopped)) + ' 个</b>'
                    '（不再给动作）<br>' + _skip_tags(stopped) + more + '</div>')
    return f'<div class="dpr-skip">{"".join(rows)}</div>'


def _review_block(review: dict | None, ai: dict | None, tips: dict | None = None) -> str:
    """今日调计划卡片（重写版）：计划名醒目、默认只展开前 5 条、细节点开看。

    数据来源优先级：tips（每天 16:00 轻量 AI 调计划）> 全量 AI 的 plan_changes > 规则层清单；
    展示前会用规则层「先观察 / 已止血」核对剔除过期动作（避免对已暂停或刚调过的计划重复下建议）。
    """
    if not review:
        return ""
    k = review.get("kpis") or {}
    rule_acts = [x for x in (review.get("actions") or []) if isinstance(x, dict)]
    hold = review.get("hold") or []
    stopped = review.get("stopped") or []
    hold_ids = {str(h.get("campaignId")) for h in hold if isinstance(h, dict) and h.get("campaignId")}
    hold_names = {str(h.get("planName") or "") for h in hold if isinstance(h, dict)}
    stop_ids = {str(s.get("campaignId")) for s in stopped if isinstance(s, dict) and s.get("campaignId")}
    stop_names = {str(s.get("planName") or "") for s in stopped if isinstance(s, dict)}

    tips_a = (tips or {}).get("advice") or {}
    tips_acts = [x for x in (tips_a.get("plan_changes") or []) if isinstance(x, dict)]
    ai_acts = [x for x in (((ai or {}).get("advice") or {}).get("plan_changes") or [])
               if isinstance(x, dict)]

    def _skip(x: dict) -> bool:
        p = _canon_plan(review, x)
        cid = str((p or {}).get("campaignId") or x.get("campaignId") or "")
        nm = str((p or {}).get("name") or x.get("name") or x.get("planName") or "")
        return cid in stop_ids or cid in hold_ids or nm in stop_names or nm in hold_names

    dropped = 0
    if tips_acts:
        acts = [x for x in tips_acts if not _skip(x)]
        dropped = len(tips_acts) - len(acts)
        source = "AI 调计划 · 日更"
    elif ai_acts:
        acts = [x for x in ai_acts if not _skip(x)]
        dropped = len(ai_acts) - len(acts)
        source = "AI 整理 · 全量报告"
    else:
        acts = [x for x in rule_acts if not _skip(x)]
        source = "规则层"
    if not acts:
        acts = [x for x in rule_acts if not _skip(x)]
        source = "规则层"
    if not acts and not hold and not stopped:
        return ""

    rng = review.get("range") or {}
    r0 = str(rng.get("start") or "")
    r1 = str(rng.get("end") or "")
    cost = float(k.get("cost") or 0)
    amt = float(k.get("amt") or 0)
    bleed = float(k.get("bleedPerDay") or 0)
    gap = k.get("roi_gap")
    n0 = sum(1 for x in acts if str(x.get("priority")) == "P0")
    n1 = sum(1 for x in acts if str(x.get("priority")) == "P1")
    n2 = sum(1 for x in acts if str(x.get("priority")) == "P2")
    todo_txt = f"P0 {n0} · P1 {n1}" + (f" · P2 {n2}" if n2 else "")
    kpi_items = [
        ("区间", f"{r0[5:]}~{r1[5:]} · {rng.get('days')}天", ""),
        ("花费", f"¥{cost:,.0f}", ""),
        ("成交", f"¥{amt:,.0f}", ""),
        ("ROI", f"{k.get('roi')} / 保本 {k.get('breakeven')}",
         "good" if (gap is not None and float(gap) >= 0) else "bad"),
    ]
    k_cpa, k_gpo, k_net = k.get("cpa"), k.get("profitPerOrder"), k.get("netPerOrder")
    if k_cpa is not None and k_gpo is not None:
        kpi_items.append(("CPA / 单均毛利", f"¥{float(k_cpa):.2f} / ¥{float(k_gpo):.2f}",
                          "good" if float(k_net or 0) >= 0 else "bad"))
    kpi_items += [
        ("待确认", todo_txt, "bad" if n0 else ""),
        ("预计止损", f"¥{bleed:,.0f}/天", ""),
        ("已核对", f"先观察 {len(hold)} · 已止血 {len(stopped)}", ""),
    ]
    kpis = "".join(f'<span class="dpr-kpi {cls}">{_AI(lab)} <b>{_AI(val)}</b></span>'
                   for lab, val, cls in kpi_items)

    summary = ""
    if tips_acts and tips_a.get("summary"):
        summary = f'<div class="dpr-sum"><b>AI 结论</b>　{_AI(str(tips_a["summary"]))}</div>'

    notes = [str(x) for x in (review.get("notes") or []) if x]
    notes_html = ""
    if notes:
        notes_html = (f'<details class="dpr-notes"><summary>数据提示 {len(notes)} 条'
                      f'（口径/异常，影响判断时先看）</summary><div class="bd">'
                      + "<br>".join(_AI(x) for x in notes) + '</div></details>')

    acts_html = ""
    if acts:
        rows = "".join(_action_row(review, x) for x in acts[:5])
        rest = acts[5:]
        more = ""
        if rest:
            more = (f'<details class="dpr-more"><summary>展开其余 {len(rest)} 条动作</summary>'
                    + "".join(_action_row(review, x) for x in rest) + '</details>')
        acts_html = (f'<div class="dpr-sec">待你确认的动作 <span class="n">{len(acts)} 条</span>'
                     f'<span class="hint">点行动作看依据 / 预期</span></div>'
                     f'<div class="dpr-list">{rows}</div>{more}')

    skip_html = _skip_block(review)
    if dropped:
        skip_html = (f'<div class="dpr-skip" style="padding-bottom:2px"><b>已核对剔除 {dropped} 条'
                     f'</b>（对应计划已暂停或刚调过，不再重复建议）</div>' + skip_html)

    ai_extra = ""
    if tips_acts:
        watch = [w for w in (tips_a.get("watch") or []) if w][:4]
        risks = [r for r in (tips_a.get("risks") or []) if r][:4]
        bits = []
        if watch:
            bits.append('<div><span class="k">观察信号：</span>'
                        + "；".join(_AI(str(w)) for w in watch) + '</div>')
        if risks:
            bits.append('<div><span class="k">AI 风险提示：</span>'
                        + "；".join(_AI(str(r)) for r in risks) + '</div>')
        if bits:
            ai_extra = f'<div class="dpr-foot">{"".join(bits)}</div>'

    raw = ""
    if (tips_acts or ai_acts) and rule_acts:
        raw = (f'<div class="dpr-skip"><details><summary>核对：规则层原始清单'
               f'（{len(rule_acts)} 条，AI 已据此整理）</summary>'
               + "".join(_action_row(review, x) for x in rule_acts[:15]) + '</details></div>')

    gen = (tips or {}).get("generatedAt") if tips_acts else review.get("generatedAt")
    hd = (f'<div class="dpr-hd"><span class="aibadge">调计划</span><h3>今日调计划</h3>'
          f'<span class="sub">{_AI(source)} · {_AI(str(gen or ""))}</span>'
          f'<span class="grow"></span>'
          f'<span class="sub" id="dailyAiTip">每天 16:00 自动生成</span>'
          f'<button class="dpr-btn" type="button" id="dailyAiBtn" onclick="regenDaily(this)">'
          f'重新生成 AI 调计划</button></div>')
    foot = ('<div class="dpr-foot">只给建议，不会自动改计划；执行前请对照证据复核。'
            '改完可在右侧追问复盘。</div>')
    return (f'<div class="dpr">{hd}<div class="dpr-kpis">{kpis}</div>{summary}{notes_html}'
            f'{acts_html}{skip_html}{ai_extra}{raw}{foot}</div>')


def render(ai, d, ui: str = "", title: str = "AI 运营分析台",
           review: dict | None = None, tips: dict | None = None) -> str:
    """渲染独立 AI 分析台（报告 + 对话框）。"""
    meta = d.get("meta") or {}
    rng = meta.get("range") or {}
    start = rng.get("start") or (meta.get("windows") or [{}])[-1].get("start") or ""
    end = rng.get("end") or (meta.get("windows") or [{}])[-1].get("end") or ""
    keys = ",".join(a.get("key", "") for a in (meta.get("accounts") or []))
    labels = " / ".join(str(a.get("label") or a.get("key")) for a in (meta.get("accounts") or []))
    review = review or (ai or {}).get("review")
    review_html = _review_block(review, ai, tips)

    # 全量解读里若也带 plan_changes（旧规则生成的），本页已经有「今日调计划」卡片了：
    # 复制一份去掉 plan_changes 再渲染，避免同一页出现两套动作（旧的那套还可能已过期）
    ai_report = ai
    if ai:
        ai_report = dict(ai)
        adv2 = dict(ai.get("advice") or {})
        adv2.pop("plan_changes", None)
        ai_report["advice"] = adv2
    report_html = report2._ai_block(ai_report, d, link=False, default_open=False)
    if not ai:
        report_html = (
            '<div class="aicard empty"><div class="aihd"><span class="aibadge off">AI</span> 暂无本区间解读'
            '</div><div class="aidisc">点下面「生成本区间解读」，AI 会套用《京东快车底层逻辑》+'
            '《1小时吃透快车》官方课程知识库，贴着本地已抓取的数据出一份详细报告（含诊断、'
            'SOP 体检（词量/配比/出价空间/观察周期）、质量分四构成、出价与保本 CPC、逐计划判断、词级建议、'
            '以及定向人群/地域等**还没用起来的功能**建议）。生成过程中可实时看到它的思考过程，'
            '中途离开页面也不会中断。</div>'
            '<div class="aidt" style="margin-top:10px"><button class="aibig" style="max-width:320px" '
            f'onclick="genAiTop(this,\'{_AI(start)}\',\'{_AI(end)}\',\'{_AI(keys)}\')">生成本区间解读</button></div></div>')

    chips = "".join(f'<button type="button" onclick="askAi(this.textContent)">{_AI(q)}</button>'
                    for q in _QUICK_MAIN)
    chips_more = "".join(f'<button type="button" onclick="askAi(this.textContent)">{_AI(q)}</button>'
                         for q in _QUICK_MORE)
    js = (f"var CHAT_START={json.dumps(start)};var CHAT_END={json.dumps(end)};"
          f"var CHAT_KEYS={json.dumps(keys)};")

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_AI(title)}</title><style>{AI_PAGE_CSS}</style></head><body>
{report2.navtop("/ai")}
<header class="top"><div class="wrap pagehead">
  <div class="eyebrow">{report2.SPIKE_SVG}AI 运营分析台</div>
  <div style="display:flex;align-items:flex-start;gap:18px;flex-wrap:wrap">
    <h1 style="flex:1;min-width:260px;margin-bottom:8px">AI 运营分析台</h1>
    <div class="actions" style="margin-top:8px">
      <a class="btn sec" href="/report?start={_AI(start)}&end={_AI(end)}&accounts={_AI(keys)}">聚合报表</a>
      <a class="btn ghost" href="/api/ai/status" target="_blank">AI 状态 JSON</a>
    </div>
  </div>
  <div class="metaline">
    <span>区间 {_AI(start)} ~ {_AI(end)}</span><span class="dot"></span>
    <span>账号 {_AI(labels)}</span><span class="dot"></span>
    <span>生成 {_AI(str((ai or {}).get("generatedAt") or "—"))}</span><span class="dot"></span>
    <span>生成状态：<b id="aistat">…</b></span>
  </div>
  {ui}
</div></header>
<div class="wrap">
  <div class="ailayout">
    <div>
      <div class="rptprog" id="rptprog" style="display:none"></div>
      {review_html}
      {report_html}
    </div>
    <aside class="chatcard">
      <div class="chathd"><span class="aibadge">AI</span><h3>就这份数据追问</h3>
        <span class="st" id="chatst">Ctrl/⌘+Enter 发送</span></div>
      <div class="modesw" style="padding:9px 14px 0">
        <label><input type="checkbox" id="agentSw" onchange="toggleAgent(this)"> 自主执行（Agent）</label>
        <span class="tag" id="modetag">（基于当前区间数据问答）</span>
      </div>
      <div class="agenthint" id="agenthint" style="display:none;margin:8px 14px 0">
        Agent 会自己查数据覆盖、按需<b>触发抓取</b>、取指标，必要时<b>写并运行新脚本</b>，
        也能直接打本机内部接口；每一步的执行过程与思考都实时可见，离开页面也不中断。
      </div>
      <div class="chatlog" id="chatlog"></div>
      <div class="chips">{chips}</div>
      <details class="chips-more"><summary>更多快捷提问（{len(_QUICK_MORE)}）</summary>
        <div class="cl">{chips_more}</div></details>
      <button id="jumpBtn" class="jumpbtn" style="display:none" type="button" onclick="jumpBottom()">↓ 回到底部</button>
      <div class="chatbox">
        <textarea id="chatq" placeholder="例如：定向人群要不要开？开的话怎么设溢价？（Ctrl/⌘+Enter 发送）"
          onkeydown="chatKeydown(event)"></textarea>
        <div class="chatrow">
          <span class="hintline">生成在服务端跑，离开页面不中断；回来会自动续看。</span>
          <button class="btn sec mini" type="button" onclick="stopChat()">断开查看</button>
          <button class="btn sec mini" type="button" onclick="clearChat()">清空</button>
          <button class="btn mini" type="button" id="chatSend" onclick="askAi()">发送</button>
        </div>
      </div>
    </aside>
  </div>
  <div class="foot" style="margin-top:20px">
    对话与「思考过程」在本机浏览器保存；生成任务在服务端执行，页面离开/刷新不中断。
    AI 生成内容仅供参考，执行前请人工复核。
  </div>
</div>
<script>{js}</script>
<script>{CHAT_JS}</script>
</body></html>"""
