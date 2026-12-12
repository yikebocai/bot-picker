## @coder
公众号固定排版
仅在生成或修改微信公众号 HTML 时使用以下样式和复制要求。制作 Redig 网站版时忽略本节全部内容。只替换内容，按需选用组件，不随选题改变配色、字体、字号或间距。字体按声明顺序使用本机可用字体，不加载外部字体或样式。
预览页使用白底单栏。#article 依次放 h1、section.lead（内含一个 p）和正文。小节用 h2，子节用 h3，普通列表用 ul 或 ol。并列对比用 ul.comparison，每张卡片用 li 包含 strong 和嵌套列表。参考来源用 h2.sources 和 ul.sources，每条只显示可点击的标题。
把下列 CSS 作为固定模板，按选择器优先级将匹配的声明写入元素的 style 属性。复制正文时保留容器的字体、颜色、行高和换行规则，去掉预览专用的限宽和外部留白。复制导语时保留完整 section 和内联样式。禁止只依赖样式表、类名或 CSS 变量。
```css
#article {box-sizing:border-box;width:100%;max-width:680px;margin:0 auto;padding:24px 16px;background-color:#fff;color:#273439;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;font-size:16px;line-height:1.88;text-align:left;word-wrap:break-word;overflow-wrap:anywhere;-webkit-text-size-adjust:100%;}
#article > h1 {margin:0 0 22px;font-size:26px;line-height:1.42;font-weight:700;color:#152831;text-wrap:balance;}
#article > section.lead {margin:0 0 26px;padding:14px 16px;background-color:#f1f7f6;border:0;border-radius:6px;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;text-align:left;}
#article > section.lead > p {margin:0;color:#365853;font-size:15px;line-height:1.8;letter-spacing:0.02em;}
#article > p {margin:0 0 17px;font-size:16px;line-height:1.88;letter-spacing:0.025em;color:#273439;}
#article > h2 {margin:36px 0 18px;padding:0 0 0 12px;border-left:4px solid #13776e;color:#163b3a;font-size:20px;font-weight:700;line-height:1.5;text-wrap:balance;}
#article > h3 {margin:26px 0 12px;font-size:17px;font-weight:700;line-height:1.6;color:#163b3a;}
#article strong {font-weight:700;color:#08665f;}
#article code {padding:0 3px;font-family:Menlo,Consolas,monospace;font-size:15px;color:#08665f;background-color:#edf6f4;border-radius:3px;}
#article pre {margin:0 0 17px;padding:14px 16px;background-color:#edf6f4;border-radius:6px;white-space:pre-wrap;overflow-wrap:anywhere;}
#article blockquote {margin:0 0 17px;padding:10px 16px;border-left:3px solid #13776e;background-color:#f1f7f6;color:#365853;font-size:15px;line-height:1.8;}
#article img {display:block;max-width:100%;height:auto;margin:18px auto;}
#article ul, #article ol {margin:0 0 17px;padding:0 0 0 19px;}
#article li {margin:0 0 8px;padding:0 0 0 2px;font-size:15px;line-height:1.8;color:#273439;}
#article ul.comparison {margin:0 0 24px;padding:0;list-style:none;}
#article ul.comparison > li {list-style:none;margin:0 0 14px;padding:14px 15px 8px;border:1px solid #dce8e6;border-radius:8px;line-height:1.5;font-size:17px;}
#article ul.comparison > li > ul {margin:8px 0 0;padding:0 0 0 19px;list-style:disc outside;}
#article > h2.sources {margin:36px 0 16px;padding:22px 0 0;border-left:0;border-top:1px solid #d6e3e1;font-size:18px;font-weight:700;line-height:1.5;color:#314c50;}
#article ul.sources {margin:0;padding:0 0 0 18px;list-style:disc outside;color:#53676b;}
#article ul.sources > li {margin:0 0 14px;padding:0 0 0 2px;font-size:14px;line-height:1.55;color:#53676b;}
#article a {color:#10675f;text-decoration:none;overflow-wrap:anywhere;}
```
顶部复制工具栏独立于 #article，背景 #f4faf7，按钮文字 14px、字重 600、圆角 9px、高度至少 44px。正文按钮用 #106f60 底白字，标题和摘要按钮用白底 #10675f 文字。打印和复制都排除工具栏。
交付前分别检查预览和复制后的富文本。用脚本逐项比对模板与实际样式，检查导语、段落、标题、列表、来源及链接。发现偏差先修正，再交付 HTML 和检查结果。
