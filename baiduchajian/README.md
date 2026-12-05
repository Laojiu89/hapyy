# 百度网盘 Loon 插件

过滤百度网盘广告，解锁部分 SVIP 功能。

- 插件：`BaiduNetdisk.plugin`（在 Loon 里添加此插件地址即可）
- 去广告脚本：`bdpan.ads.js`（V1.0.5）
- SVIP 解锁脚本：`bdpan.unlock.js`（V1.0.2）
- 会员权益脚本：`bdcloud.js`（SVIP10 会员状态）

## 安装

在 Loon → 插件 → 右上角 `+` → 输入插件地址：

```
https://raw.githubusercontent.com/Laojiu89/hapyy/main/baiduchajian/BaiduNetdisk.plugin
```

## 内容

- `[rewrite_local]` 18 条规则：去广告 15 条、SVIP 解锁 2 条、会员权益 1 条
- `[Rewrite]` 14 条新语法规则：拦截推广、开屏、热搜、短剧等请求，过滤首页金刚区
- `[mitm]` hostname：pan.baidu.com, afd.baidu.com

## 来源

- 原插件主页：https://pan.baidu.com/
- 作者：loon
- 原脚本：https://pan.baidu.com/

## 注意

- 最低 Loon 版本：3.5.3(1014)
- 需开启 MitM（hostname：pan.baidu.com, afd.baidu.com）
