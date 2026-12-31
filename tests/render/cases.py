code={
'ruby':'''# Flag the slow requests
def slow_ids(rows, limit = 200)
  rows.select { |r| r[:ms] > limit }.map { |r| r[:id] }
end
puts "Slow: #{slow_ids(rows).join(', ')}"''',
'go':'''// Count samples above a threshold.
func CountSlow(ms []int, threshold int) int {
    total := 0
    for _, n := range ms {
        if n > threshold { total++ }
    }
    return total
}''',
'python':'''# Keep the slowest region first
def ranking(rows: list[dict]) -> list[str]:
    ordered = sorted(rows, key=lambda r: -r["p95"])
    return [f"{r['city']}: {r['p95']} ms" for r in ordered]''',
'sql':'''-- Slow regions, most severe first
SELECT region, percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) AS p95
FROM requests
WHERE status = 'ok' AND ms > 100
GROUP BY region
ORDER BY p95 DESC;''',
'shell':'''#!/bin/sh
set -eu
for f in *.csv; do
  printf '%s: ' "$f"
  wc -l < "$f"
done''',
'js':'''const slow = jobs.filter(j => j.ms > 200);
console.log(`slow: ${slow.length}`);''',
'json':'''{"region": "Sydney", "ms": 247, "active": true, "err": null}''',
'html':'''<a href="/stats" class="slow">Render &amp; compare</a>''',
'css':'''body { color: #eee; margin: 1.5rem; }''',
'java':'''public static int twice(int n) { return n * 2; }''',
'cpp':'''#include <vector>
std::vector<int> values{1, 2, 3};''',
'c':'''int main(void) { printf("hi\\n"); return 0; }''',
'csharp':'''public static string Label(int n) => $"Rows: {n}";''',
'php':'''<?php echo "Hello $name"; ?>''',
'lua':'''local x = { a = 42 } -- value''',
'kotlin':'''fun main() { println("Hello") }''',
'swift':'''let score: Int = 42 // current''',
'blood':'''pub fn twice(n: u64) -> u64 { n * 2 }''',
'yaml':'''server:
  port: 8080
  debug: false''',
'rust':'''fn main() { let n = 3; println!("{n}"); }''',
'diff':'''@@ -1 +1 @@
-timeout: 2
+timeout: 10''',
'toml':'''[server]
port = 8080
host = "localhost"''',
'ts':'''type Sample = { city: string; ms: number };
const slow = (s: Sample): boolean => s.ms > 200;'''}
def fence(name):return '```'+name+'\n'+code[name]+'\n```'
scenes={
 'table':('## Regional latency\n\n**Sydney** has the highest p95. The target is `200 ms`.\n\n| Region | p95 | Status |\n| :----- | ---: | :----: |\n| Sydney | 247 ms | **Slow** |\n| Dublin | 191 ms | Pass |\n| Tokyo | 113 ms | Pass |\n\n[Open report](https://example.org/latency)',80,17),
 'narrow':('## Inventory\n\n| Location | Observations | Owner |\n| --- | --- | --- |\n| Café | Instrumentation missing | Platform |\n| 東京 | Buffering on mobile | Client |',36,18),
 'nested':('Release checklist\n=================\n\n> **Reminder:** ship the *small* fix first.\n>\n> - [x] Reproduce `ask`\n> - [ ] Compare the new build\n>   - Check ~~old~~ **new** renderer\n>   - Try [the docs][docs]\n\n---\n\n![Latency plot](plot.png) &amp; the final report.\n\n[docs]: https://example.org/docs',80,17),
 'terms':('## Terminology\n\np95\n: Latency below which **95%** of requests finish.\n\nSLO\n: A target for service reliability.\n\nSee https://example.org/status or <ops@example.org>.',72,15),
 'mixed':('## Inspect the data\n\n'+fence('shell')+'\n\n'+fence('json'),80,16),
 **{lang:('## '+label+'\n\n'+fence(lang),80,14) for lang,label in [('ruby','Ruby'),('go','Go'),('python','Python'),('sql','SQL')]}}
