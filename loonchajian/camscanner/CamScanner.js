// 扫描全能王解锁部分高级特权
// 作者: 猫猫
let obj = JSON.parse($response.body);
obj = {"data":{"psnl_vip_property":{"expiry":"2013017600"}}};
$done({body: JSON.stringify(obj)});
