// 回家节点解析器(诊断版): 记录 Loon 传进来的参数结构
try {
  console.log('[home-parser] argument=' + JSON.stringify($argument));
  console.log('[home-parser] environment=' + JSON.stringify(typeof $environment !== 'undefined' ? $environment : null));
  console.log('[home-parser] script=' + JSON.stringify(typeof $script !== 'undefined' ? {name:$script.name} : null));
} catch (e) { console.log('[home-parser] err ' + e); }
$done({});
