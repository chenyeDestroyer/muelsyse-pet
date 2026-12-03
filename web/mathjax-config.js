// MathJax 3 的启动配置。
//
// 为什么单独一个文件：CSP 是 script-src 'self'，内联 <script> 会被直接拦截，
// 所以不能在 index.html 里写一段 <script>window.MathJax = {...}</script>。
// 这个文件必须在 mathjax-tex-svg.js 之前加载，MathJax 启动时才会读到配置。
//
// typeset: false —— 不让 MathJax 自动扫描并处理整页。
// 公式由 app.js 在渲染每条消息时按需调用 MathJax.tex2svg() 生成，
// 这样和 Markdown 清洗的先后顺序才是确定的，也不依赖加载时序。
window.MathJax = {
  startup: { typeset: false },
  svg: { fontCache: 'none' },
  options: { enableMenu: false },
  tex: {
    // 公式来自模型输出，补几个常见宏，减少渲染失败。
    packages: { '[+]': ['ams', 'boldsymbol'] },
    inlineMath: [['$', '$'], ['\\(', '\\)']],
    displayMath: [['$$', '$$'], ['\\[', '\\]']],
  },
};