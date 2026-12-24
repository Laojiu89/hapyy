// IP4P 节点解析器: 粘贴节点链接自动识别协议(vmess/vless/ss/trojan),
// 从 IP4P AAAA 记录解出最新 IP+端口替换后拼节点行
// 链接与域名由插件参数在本地填写,脚本不含任何个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || '';
const link = String(args.node_link || '').trim();
const nameOverride = args.node_name || '';
function b64decode(s) {
  s = s.replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  return decodeURIComponent(escape(atob(s)));
}
function parseQuery(q) {
  const o = {};
  (q || '').split('&').forEach(p => {
    const i = p.indexOf('=');
    if (i > 0) o[decodeURIComponent(p.slice(0, i))] = decodeURIComponent(p.slice(i + 1));
  });
  return o;
}
function build(ip, port) {
  let name = nameOverride || 'Home';
  try {
    if (link.startsWith('vmess://')) {
      const rest = link.slice(8);
      const q = parseQuery(rest.split('?')[1] || '');
      if (q.remarks) name = nameOverride || decodeURIComponent(q.remarks);
      let uuid = '', host = '', path = '/', tls = false;
      const main = rest.split('?')[0];
      try {
        const j = JSON.parse(b64decode(main));
        uuid = j.id || ''; host = j.host || ''; path = j.path || '/'; tls = j.tls === 'tls';
        if (j.ps) name = nameOverride || j.ps;
      } catch (e) {
        const m = b64decode(main).match(/^[^:]*:([^@]+)@/);
        uuid = m ? m[1] : '';
        const obfs = q.obfsParam ? JSON.parse(q.obfsParam) : {};
        host = obfs.Host || q.host || ''; path = q.path || '/';
      }
      return name + ' = vmess,' + ip + ',' + port + ',none,"' + uuid +
        '",transport=ws,alterId=0,path=' + path + ',host=' + host + ',over-tls=' + tls + ',udp=true';
    }
    if (link.startsWith('vless://')) {
      const m = link.match(/^vless:\/\/([^@]+)@[^/?#]+(?:\?([^#]*))?(?:#(.*))?/);
      const q = parseQuery(m[2] || '');
      if (m[3]) name = nameOverride || decodeURIComponent(m[3]);
      const tls = q.security === 'tls' || q.security === 'reality';
      return name + ' = vless,' + ip + ',' + port + ',"' + m[1] +
        '",transport=' + (q.type || 'ws') + ',path=' + (q.path || '/') + ',host=' + (q.host || '') +
        ',over-tls=' + tls + ',udp=true';
    }
    if (link.startsWith('trojan://')) {
      const m = link.match(/^trojan:\/\/([^@]+)@[^/?#]+(?:\?([^#]*))?(?:#(.*))?/);
      const q = parseQuery(m[2] || '');
      if (m[3]) name = nameOverride || decodeURIComponent(m[3]);
      return name + ' = trojan,' + ip + ',' + port + ',"' + decodeURIComponent(m[1]) +
        '",transport=' + (q.type || 'ws') + ',path=' + (q.path || '/') + ',host=' + (q.host || q.sni || '') +
        ',over-tls=true,udp=true';
    }
    if (link.startsWith('ss://')) {
      const m = link.match(/^ss:\/\/([^@#]+)@[^#]+(?:#(.*))?/);
      let cred = m[1];
      try { cred = b64decode(cred); } catch (e) { cred = decodeURIComponent(cred); }
      const i = cred.indexOf(':');
      if (m[2]) name = nameOverride || decodeURIComponent(m[2]);
      return name + ' = shadowsocks,' + ip + ',' + port + ',' + cred.slice(0, i) +
        ',"' + cred.slice(i + 1) + '",udp=true';
    }
  } catch (e) {}
  return name + ' = vmess,' + ip + ',' + port + ',none,"",transport=ws,alterId=0,path=/,host=,over-tls=false,udp=true';
}
function decode(raw) {
  const parts = String(raw).replace('::', ':0:0:0:0:').split(':');
  const port = parseInt(parts[5] || '0', 16);
  const hi = parseInt(parts[6] || '0', 16), lo = parseInt(parts[7] || '0', 16);
  return [(hi >> 8) + '.' + (hi & 255) + '.' + (lo >> 8) + '.' + (lo & 255), port];
}
function viaDns() {
  try {
    $dns.query({ domain: domain, type: 'AAAA' }, (err, records) => {
      let ip = domain, port = 0;
      try {
        for (const a of (records.answers || [])) {
          if (!String(a.value).startsWith('2001')) continue;
          [ip, port] = decode(a.value);
        }
      } catch (e) {}
      $done(build(ip, port));
    });
  } catch (e) { $done(build(domain, 0)); }
}
// $dns 有长缓存会拿到旧记录,优先 DoH 查最新,失败再走 $dns
try {
  $httpClient.get({ url: 'https://dns.alidns.com/resolve?name=' + domain + '&type=AAAA', timeout: 10000 },
    (err, resp, data) => {
      try {
        const d = JSON.parse(data);
        for (const a of (d.Answer || [])) {
          if (!String(a.data).startsWith('2001')) continue;
          const [ip, port] = decode(a.data);
          $done(build(ip, port));
          return;
        }
      } catch (e) {}
      viaDns();
    });
} catch (e) { viaDns(); }
