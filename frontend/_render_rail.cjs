const echarts = require('echarts');
(async () => {
  const res = await fetch('http://localhost:3018/api/lifecycle?symbol=000905.SH&threshold=0.25');
  const d = await res.json();
  const rails = d.rails;
  const ordered = [...rails.filter(r => !r.current), ...rails.filter(r => r.current)];
  const cur = ordered.find(r => r.current);
  const allY = ordered.flatMap(r => [...r.up_y, ...r.dn_y]);
  const yMin = Math.max(0.5, Math.floor(Math.min(...allY) * 20 - 1) / 20);
  const yMax = Math.max(1.2, Math.ceil(Math.max(...allY) * 1.06 * 10) / 10);
  const markLineData = [{ xAxis: 1 }];
  if (d.scenarios?.next_down && cur) markLineData.push({ yAxis: d.scenarios.next_down.kill_px / cur.low_px });
  const option = {
    animation: false,
    xAxis: { type: 'value', min: 0, max: 2 },
    yAxis: { type: 'log', min: yMin, max: yMax },
    series: [
      ...ordered.map(r => ({
        type: 'line', data: [...r.up_x.map((x,j)=>[x,r.up_y[j]]), ...r.dn_x.map((x,j)=>[x,r.dn_y[j]])],
        markLine: r.current ? { symbol: 'none', data: markLineData } : undefined,
      })),
      { type: 'scatter', data: ordered.filter(r=>r.current).map(r=>[r.dn_x[r.dn_x.length-1], r.dn_y[r.dn_y.length-1]]) },
    ],
  };
  try {
    const chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width: 800, height: 340 });
    chart.setOption(option);
    const svg = chart.renderToSVGString();
    console.log('SVG OK length', svg.length, 'hasNaN', svg.includes('NaN'));
    const paths = (svg.match(/<path[^>]*d="([^"]*)"/g) || []);
    console.log('paths', paths.length, 'empty', paths.filter(p=>/d=""|d="M "/.test(p)).length);
  } catch (e) {
    console.log('RENDER ERROR:', e && e.message);
  }
})();
