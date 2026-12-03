# Gemini Local Workspace & Skill Bridge MCP Server

MCP Server chạy hoàn toàn trên máy local (thuần Python 3.10+, **không cần cài thêm thư viện ngoài**), cho phép **Gemini CLI** (hoặc các MCP client khác) kết nối, đọc/chỉnh sửa mã nguồn trong bất kỳ thư mục nào bạn chỉ định trong prompt, và sử dụng các skill cài sẵn như **CodeGraph** (`codegraph`) hay **REA** (`rea`) qua 3 cơ chế: đọc `SKILL.md`, chạy CLI/Terminal, hoặc **gọi trực tiếp MCP server con qua MCP-to-MCP Bridge**.

---

## 1. Tính năng chính

### Quản lý thư mục động theo prompt & thao tác mã nguồn an toàn
- `set_workspace` / `get_workspace`: Chuyển nhanh thư mục dự án theo đường dẫn bạn nhập trong prompt; tự động quét sẵn skill và file cấu hình MCP trong thư mục đó. Hỗ trợ `MCP_ALLOWED_ROOTS` để khóa phạm vi truy cập nếu muốn.
- `list_directory`, `read_file`, `search_code`: Duyệt cây thư mục, đọc file kèm số dòng, tìm kiếm text/regex (tự dùng `ripgrep` nếu có, fallback Python nếu không).
- `edit_file`, `write_file`, `delete_file`: Sửa code chính xác theo khối (trả về unified diff), tạo/ghi đè hoặc xóa file với lớp bảo vệ chống path traversal ra ngoài workspace.

### Sử dụng skill cài sẵn trong thư mục code (`codegraph`, `rea`, v.v.)
1. **Đọc skill (`SKILL.md`)**: `discover_skills` và `read_skill` tự quét `.agents/skills/`, `.gemini/skills/`, `.claude/skills/`, `.cursor/skills/`, `skills/` (cả trong dự án lẫn thư mục global `~/.agents/skills`, `~/.gemini/skills`, ...), đồng thời expose qua MCP Resources (`skill://<name>`).
2. **Gọi qua Terminal / CLI Fallback**: `invoke_skill_cli` và `run_terminal_command` cho phép Gemini chạy trực tiếp CLI của skill (như `codegraph init`, `codegraph query ...`, `rea analyze ...`, `rea doctor`) hoặc script trong thư mục `scripts/` của skill với `cwd` trỏ đúng thư mục dự án.
3. **Cầu nối MCP-to-MCP (`MCP Bridge`)**: `discover_project_mcps`, `list_downstream_mcp_tools`, `call_downstream_mcp_tool`, `close_downstream_mcp` cho phép server này **spawn và giữ phiên (session pooling)** với các MCP server con chạy qua `stdio` (như `codegraph serve --mcp`, `rea mcp`, hoặc bất kỳ server nào khai báo trong `.mcp.json` / `.gemini/settings.json` của dự án) rồi chuyển tiếp lời gọi tool về cho Gemini.

---

## 2. Yêu cầu hệ thống

- Python **3.10** trở lên (không cần `pip install`).
- [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) đã cài đặt trên máy.
- (Tùy chọn) Các CLI/skill bạn muốn dùng trong dự án như [CodeGraph](https://terminalskills.io/skills/codegraph) hoặc [REA](https://www.mdskills.ai/skills/rea).

---

## 3. Cách cài đặt & kết nối với Gemini CLI

### Cách 1: Cài nhanh tự động (khuyên dùng — chế độ `stdio`)
Chạy lệnh sau trong thư mục giải nén `gemini-local-mcp`:

```bash
python3 setup_gemini.py --mode stdio
```

Nếu muốn giới hạn Gemini chỉ được phép truy cập bên trong một số thư mục gốc nhất định (ví dụ `~/Projects`):

```bash
python3 setup_gemini.py --mode stdio --allowed-roots "$HOME/Projects"
```

Script sẽ tự động sao lưu `~/.gemini/settings.json` (nếu đã tồn tại) rồi thêm mục `local-workspace` vào `mcpServers`.

### Cách 2: Cấu hình thủ công qua `~/.gemini/settings.json`

**Chế độ `stdio`** (Gemini CLI tự khởi chạy server khi mở):
```json
{
  "mcpServers": {
    "local-workspace": {
      "command": "python3",
      "args": ["/DUONG/DAN/TUYET/DOI/TOI/gemini-local-mcp/server.py"],
      "timeout": 120000
    }
  }
}
```

**Chế độ `Streamable HTTP`** (chạy server riêng ở nền rồi kết nối qua `httpUrl` — theo [tài liệu MCP của Gemini CLI](https://geminicli.com/docs/tools/mcp-server/), Gemini CLI dùng trường `httpUrl` cho Streamable HTTP):

1. Khởi chạy server trên terminal:
   ```bash
   python3 server.py --transport http --host 127.0.0.1 --port 8765
   ```
2. Thêm vào `~/.gemini/settings.json`:
   ```json
   {
     "mcpServers": {
       "local-workspace": {
         "httpUrl": "http://127.0.0.1:8765/mcp",
         "timeout": 120000
       }
     }
   }
   ```

### Kiểm tra kết nối
Khởi động lại Gemini CLI và chạy lệnh:
```text
/mcp list
```
Bạn sẽ thấy server `local-workspace` ở trạng thái sẵn sàng với 14 tool.

---

## 4. Ví dụ prompt sử dụng với Gemini

1. **Đọc và sửa code trong thư mục bất kỳ:**
   > Hãy đặt workspace là `/Users/me/projects/my-api`, tìm nơi xử lý JWT auth và sửa lỗi hết hạn token trong `src/auth.py`.

2. **Dùng skill `codegraph` (qua MCP Bridge hoặc CLI):**
   > Mở thư mục `/Users/me/projects/my-api`, kiểm tra các skill có sẵn, dùng `codegraph` (gọi qua MCP nếu có, không thì chạy CLI qua terminal) để xem những hàm nào đang gọi `calculate_total` trước khi sửa.

3. **Dùng skill `rea` trong thư mục dự án:**
   > Đặt workspace là `/Users/me/projects/target-app`, đọc hướng dẫn skill `rea` trong `.agents/skills` rồi chạy `rea` qua MCP bridge hoặc terminal để phân tích file binary mục tiêu.

---

## 5. Chạy bộ kiểm thử tự động

```bash
python3 -m unittest discover -s tests -v
```
