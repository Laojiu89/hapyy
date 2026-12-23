// 回家节点定时刷新: 测节点,不通就刷新订阅
const args = typeof $argument !== 'undefined' ? $argument : {};
const subName = args.sub_name || '回家';
const nodeName = args.node_name || 'Ipv4家里';
const token = args.token || '';
const cooldownMin = Number(args.cooldown_min || 10);
const notify = args.notify !== false && args.notify !== 'false';
const MCP = 'http://127.0.0.1:9270/mcp';

function mcpCall(name, arguments_, cb) {
  $httpClient.post({
    url: MCP,
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token, 'Host': '127.0.0.1:9270' },
    body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: name, arguments: arguments_ } }),
    timeout: 20
  }, (err, resp, data) => {
    if (err) return cb(err);
    try { cb(null, JSON.parse(data)); } catch (e) { cb(e); }
  });
}
function done(msg) { if (msg) console.log('[回家刷新] ' + msg); $done(); }
function tell(title, body) { if (notify) $notification.post(title, '', body); }

if (!token) { done('未填 token,跳过'); }
else {
  mcpCall('loon_benchmark_node', { node: nodeName }, (err, res) => {
    const sc = res && res.result && res.result.structuredContent;
    const ok = !err && sc && sc.result === 'success';
    if (ok) return done(nodeName + ' 正常 ' + JSON.stringify(sc.results || {}));
    const last = Number($persistentStore.read('home_refresh_last') || 0);
    if (Date.now() - last < cooldownMin * 60000) return done(nodeName + ' 不通,但在冷却期,跳过刷新');
    $persistentStore.write(String(Date.now()), 'home_refresh_last');
    tell('回家节点不通', nodeName + ' 检测失败,正在刷新订阅「' + subName + '」');
    mcpCall('loon_node_subscription_refresh', { name: subName }, (err2, res2) => {
      const sc2 = res2 && res2.result && res2.result.structuredContent;
      if (!err2 && sc2 && !sc2.error) { tell('回家订阅已刷新', '「' + subName + '」刷新成功'); done('刷新成功'); }
      else { tell('回家订阅刷新失败', JSON.stringify(sc2 || err2)); done('刷新失败 ' + JSON.stringify(sc2 || err2)); }
    });
  });
}
