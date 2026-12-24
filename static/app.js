'use strict';
const $ = id => document.getElementById(id);
const source = $('source');
const sample = `产品试点会议记录\n本周完成了资料导入流程的原型，试点对象为 12 位研究人员。\n访谈发现，大家最关注信息来源是否可靠，以及能否快速找到下一步行动。\n目前的风险是长文档处理时间偏长，需要先用小规模样本验证体验。\n待办：小林负责在周五前收集 5 份测试资料。\n待办：小周下周一提交原型反馈，团队随后确认下一轮范围。`;
let busy = false;
let copiedText = '';
let enabled = false;
let configReady = false;
const selectedMode = () => document.querySelector('input[name="mode"]:checked').value;
function count() {
  const n = Array.from(source.value).length;
  $('count').textContent = `${n.toLocaleString('en-US')} / 8,000`;
  $('count').classList.toggle('over', n > 8000);
  $('generate').disabled = busy || !configReady || n > 8000;
}
function clearResult() {
  copiedText = '';
  $('copy').disabled = true;
  $('result').hidden = true;
  $('empty').hidden = false;
  for (const id of ['summary', 'points', 'todos', 'result-mode']) $(id).textContent = '';
}
function updateMode() {
  $('mode-note').textContent = selectedMode() === 'mock'
    ? '离线模拟按原文顺序截取句子和关键词匹配待办，不使用 AI。'
    : enabled ? '点击生成后，资料将发送至 xAI，可能产生费用。服务端需配置密钥和模型。'
      : '当前服务未启用 Grok。请按 README 使用 --enable-grok 启动并配置环境变量。';
}
function setBusy(value) {
  busy = value;
  for (const id of ['example', 'clear', 'modes']) $(id).disabled = value;
  source.disabled = value;
  $('generate').textContent = value ? '正在整理，请稍候…' : '生成简报 ↗';
  document.querySelector('.result-panel').setAttribute('aria-busy', String(value));
  count();
}
source.addEventListener('input', () => { count(); clearResult(); $('error').hidden = true; $('status').textContent = '资料已更新，点击生成简报。'; });
$('example').addEventListener('click', () => { source.value = sample; clearResult(); count(); $('error').hidden = true; $('status').textContent = '已填入示例，可以生成简报。'; source.focus(); });
$('clear').addEventListener('click', () => { source.value = ''; clearResult(); count(); $('error').hidden = true; $('status').textContent = '已清空本页输入与结果。'; source.focus(); });
document.querySelectorAll('input[name="mode"]').forEach(radio => radio.addEventListener('change', () => { updateMode(); clearResult(); $('error').hidden = true; $('status').textContent = '已切换模式，点击生成简报。'; }));
function render(data) {
  $('summary').textContent = data.summary;
  for (const field of ['points', 'todos']) {
    $(field).replaceChildren();
    const items = data[field].length ? data[field] : [field === 'todos' ? '未提取到明确待办，请核对原文。' : '未提取到要点。'];
    for (const item of items) {
      const li = document.createElement('li');
      li.textContent = item;
      $(field).appendChild(li);
    }
  }
  const label = data.mode === 'mock' ? '离线模拟结果 · 规则提取，未调用 AI' : 'Grok 生成结果 · 请核对原文';
  $('result-mode').textContent = label;
  copiedText = `${label}\n\n摘要\n${data.summary}\n\n要点\n${data.points.map(s => '• ' + s).join('\n')}\n\n待办\n${data.todos.length ? data.todos.map(s => '□ ' + s).join('\n') : '未提取到明确待办，请核对原文。'}`;
  $('empty').hidden = true;
  $('result').hidden = false;
  $('copy').disabled = false;
}
$('generate').addEventListener('click', async () => {
  if (busy) return;
  $('error').hidden = true;
  if (!source.value.trim()) { $('error').textContent = '请先粘贴需要整理的资料，或填入示例。'; $('error').hidden = false; source.focus(); return; }
  if (Array.from(source.value).length > 8000) return;
  clearResult();
  setBusy(true);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 35000);
  $('status').textContent = selectedMode() === 'mock' ? '正在按离线规则提取…' : '正在等待 Grok 返回，请稍候…';
  try {
    const response = await fetch('/api/brief', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({text: source.value, mode: selectedMode()}), signal: controller.signal, cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '生成失败，请重试。');
    render(data);
    $('status').textContent = '简报已生成，可核对原文并复制结果。';
  } catch (error) {
    $('error').textContent = error.name === 'AbortError' ? '等待超时，请重试。服务端已发出的请求可能仍在处理。' : error instanceof TypeError ? '无法连接本地服务，请确认服务正在运行。' : error.message;
    $('error').hidden = false;
    $('status').textContent = '本次未生成结果，输入仍保留在本页。';
  } finally { clearTimeout(timer); setBusy(false); }
});
$('copy').addEventListener('click', async () => {
  try { await navigator.clipboard.writeText(copiedText); $('status').textContent = '已复制简报。'; }
  catch { $('error').textContent = '浏览器未允许复制，请手动选择右侧结果复制。'; $('error').hidden = false; }
});
async function init() {
  count();
  try {
    const response = await fetch('/api/config', {cache: 'no-store'});
    if (!response.ok) throw new Error();
    const config = await response.json();
    enabled = config.grokEnabled;
    configReady = true;
    updateMode();
    count();
  } catch { $('error').textContent = '无法读取本地服务配置，请确认服务已启动并刷新页面。'; $('error').hidden = false; }
}
init();
