// 回家节点解析器: 从 IP4P AAAA 记录取最新端口,拼 vmess 节点
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || 'wun.laojiu89.cn';
const uuid = args.uuid || '';
const name = args.node_name || 'Ipv4家里';
function build(port) {
  const uri = 'vmess://' + 'none:' + uuid + '@' + domain + ':' + port +
    '?path=/&remarks=' + encodeURIComponent(name) +
    '&obfsParam=' + encodeURIComponent('{"Host":"www.baidu.com"}') +
    '&obfs=websocket&udp=1&alterId=0';
  $done({ content: btoa(uri) });
}
$httpClient.get({
  url: 'https://cloudflare-dns.com/dns-query?name=' + domain + '&type=AAAA',
  headers: { 'accept': 'application/dns-json' }, timeout: 15
}, (err, resp, data) => {
  let port = 24580;
  try {
    const ans = JSON.parse(data).Answer || [];
    for (const a of ans) {
      const parts = String(a.data).replace('::',':0:0:0:0:').split(':');
      // IP4P: 2001:0000:xxxx:xxxx:... 端口在第3-4段拼的32位里高16位? 取末段尝试
      if (parts[0] === '2001') {
        const hi = parseInt(parts[5] || '0', 16);
        if (hi > 0) port = hi;
      }
    }
  } catch (e) {}
  build(port);
});
