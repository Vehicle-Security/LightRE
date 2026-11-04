目标函数：{{FUNCTION}}（RVA 空间，范围 {{FUNCTION}}–{{END}}）
原始 SO：{{BINARY}}
现有工件（只读）：{{ARTIFACT}}
待解析的间接跳转站点（RVA）：
{{SITES}}
任务目录（调查代码与产出写这里）：{{TASK_DIR}}

候选输出：{{TASK_DIR}}/candidates.json
格式：JSON 数组，每个元素是一张表的声明：

```json
[{"site_rva": 41544, "table_rva": 18152, "encoding": "rel32",
  "anchor_rva": 267576, "count": 16, "note": "依据一句话"}]
```

- `site_rva` 必须取自上面的待解析清单；`encoding` 支持 rel32/abs64。
- 工具按 encoding 从 {{BINARY}} 的 `table_rva` 处读取 `count` 个项并解码，
  每个落点必须落在 {{FUNCTION}}–{{END}} 内且 4 字节对齐；解码不到位的
  声明会被整表拒绝并记录原因。
- 解析不了的站点不要出声明；在正文里给出证据和下一步建议。
