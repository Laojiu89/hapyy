// IP4P 节点解析器: 从 IP4P AAAA 记录解出 IP+端口,按所选协议拼节点行
// 每种协议用各自的参数;所有节点信息在本地填写,脚本不含个人信息
const args = typeof $argument !== 'undefined' && $argument ? $argument : {};
const domain = args.domain || '';
const name = args.node_name || 'Home';
const protocol = String(args.protocol || 'vmess').toLowerCase();
function nodeLine(ip, port) {
  if (protocol === 'vless') {
    return name + ' = vless,' + ip + ',' + port + ',"' + (args.vless_uuid || '') +
      '",transport=ws,path=' + (args.vless_path || '/') + ',host=' + (args.vless_host || '') +
      ',over-tls=' + (args.vless_tls === true || args.vless_tls === 'true') + ',udp=true';
  }
  if (protocol === 'ss' || protocol === 'shadowsocks') {
    return name + ' = shadowsocks,' + ip + ',' + port + ',' + (args.ss_method || 'aes-128-gcm') +
      ',"' + (args.ss_password || '') + '",udp=true';
  }
  if (protocol === 'trojan') {
    return name + ' = trojan,' + ip + ',' + port + ',"' + (args.trojan_password || '') +
      '",transport=ws,path=' + (args.trojan_path || '/') + ',host=' + (args.trojan_host || '') +
      ',over-tls=true,udp=true';
  }
  return name + ' = vmess,' + ip + ',' + port + ',none,"' + (args.vmess_uuid || '') +
    '",transport=ws,alterId=0,path=' + (args.vmess_path || '/') + ',host=' + (args.vmess_host || '') +
    ',over-tls=' + (args.vmess_tls === true || args.vmess_tls === 'true') + ',udp=true';
}
try {
  $dns.query({ domain: domain, type: 'AAAA' }, (err, records) => {
    let ip = domain, port = 0;
    try {
      for (const a of (records.answers || [])) {
        const raw = String(a.value);
        if (!raw.startsWith('2001')) continue;
        const parts = raw.replace('::', ':0:0:0:0:').split(':');
        port = parseInt(parts[5] || '0', 16);
        const hi = parseInt(parts[6] || '0', 16), lo = parseInt(parts[7] || '0', 16);
        ip = (hi >> 8) + '.' + (hi & 255) + '.' + (lo >> 8) + '.' + (lo & 255);
      }
    } catch (e) {}
    $done(nodeLine(ip, port));
  });
} catch (e) { $done(nodeLine(domain, 0)); }
