# 百度网盘 Loon 插件

过滤百度网盘广告，解锁部分 SVIP 功能。

文件夹结构：

```
loonchajian/
  ├── README.md（本文件）
  └── baidu/
      ├── BaiduNetdisk.plugin（插件本体）
      ├── bdpan.ads.js（去广告脚本 V1.0.5）
      ├── bdpan.unlock.js（SVIP 解锁脚本 V1.0.2）
      └── bdcloud.js（会员权益脚本，SVIP10 会员状态）
```

## 安装

在 Loon → 插件 → 右上角 `+` → 输入插件地址（要用 raw 地址，不要用 github.com/.../blob/... 网页地址）：

```
https://raw.githubusercontent.com/Laojiu89/hapyy/main/loonchajian/baidu/BaiduNetdisk.plugin
```

## 内容

- `[Rewrite]` 14 条规则（新语法：7 reject_dict + 1 response.json.jq + 6 reject）
- `[Script]` 6 个脚本：去广告 3 个、SVIP 解锁 2 个、会员权益 1 个（走 jsDelivr CDN）
- `[mitm]` hostname：pan.baidu.com, afd.baidu.com

## 信息

- 作者：loon
- 主页：https://pan.baidu.com/
- 最低 Loon 版本：3.5.3(1014)
- 需开启 MitM（hostname：pan.baidu.com, afd.baidu.com）
