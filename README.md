# Gemini Local Workspace & Skill Bridge MCP Server

**Language / Ngôn ngữ:** [English](#english) | [Tiếng Việt](#tiếng-việt)

---

<a id="english"></a>
## English

A zero-dependency local **Model Context Protocol (MCP)** server written in pure Python 3.10+. It lets **Gemini Web** and **Gemini CLI** connect to your machine, read and edit code inside any directory you specify in your prompt, automatically load `AGENTS.md` / `GEMINI.md` / `CLAUDE.md`, invoke installed coding-agent skills such as [CodeGraph](https://terminalskills.io/skills/codegraph) (`codegraph`) and [REA](https://www.mdskills.ai/skills/rea) (`rea`) via terminal or an MCP-to-MCP bridge, and monitor every tool call live on a **Local Activity Dashboard**.

### 1. Key Features

- **Dynamic Workspace & Safe Code Operations:**
  - `set_workspace` / `get_workspace`: Switch the active project directory from your prompt; automatically reads `AGENTS.md` / `GEMINI.md` / `CLAUDE.md` at the project root and discovers installed skills and project MCP configs. Supports `--allowed-roots` (`MCP_ALLOWED_ROOTS`) to restrict filesystem scope.
  - `list_directory`, `read_file`, `search_code`: Browse directory trees, read files with line numbers, and search text/regex (uses `ripgrep` when installed, with a pure-Python fallback; skips `.git`, `.codegraph`, `node_modules`, and large lockfiles).
  - `edit_file`, `multi_edit_file`, `write_file`, `delete_file`: Exact search-and-replace editing (single or atomic multi-edit) while preserving original `CRLF`/`LF` line endings and returning unified diffs, with path-traversal protection.
- **3-Layer Skill Support (`codegraph`, `rea`, etc.):**
  1. **Skill Instructions (`SKILL.md`):** `discover_skills` and `read_skill` scan project and global skill folders (`.agents/skills`, `.gemini/skills`, `.claude/skills`, `.cursor/skills`, `skills/`) and expose them as MCP Resources (`skill://<name>`).
  2. **Terminal & CLI Fallback:** `invoke_skill_cli` and `run_terminal_command` run skill CLIs, bundled scripts, `git`, and test suites with UTF-8 output and selectable shell (`auto`, `cmd`, `powershell`, `bash`).
  3. **MCP-to-MCP Bridge:** `discover_project_mcps`, `list_downstream_mcp_tools`, `call_downstream_mcp_tool`, and `close_downstream_mcp` spawn and pool downstream stdio MCP servers (such as `codegraph serve --mcp` or servers in `.mcp.json`).
- **Real-Time Local Activity Dashboard:** Built-in web UI at `http://127.0.0.1:8765/dashboard` (strictly locked to `localhost`) to inspect every READ, WRITE, EXEC, and WORKSPACE call live with unified diffs and command output.

### 2. Requirements

- **Python 3.10+** (standard library only — no `pip install` required).
- For **Gemini Web**: a tunnel tool such as [ngrok](https://ngrok.com/), [tunnl.gg](https://tunnl.gg/ngrok-alternative) (uses built-in `ssh`), or Cloudflare Tunnel (`cloudflared`).
- For **Gemini CLI**: [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) installed locally.

### 3. Running the MCP Server & Connecting to Gemini Web

#### Step 1: Start the server in Streamable HTTP mode
Run in PowerShell / Terminal inside `gemini-local-mcp` (use `--allowed-roots` to restrict access and optionally `--auth-token` for extra security):

```powershell
# Basic (recommended: always pass --allowed-roots)
python server.py --transport http --host 127.0.0.1 --port 8765 --allowed-roots "D:\Coding"

# With an optional secret token (protects your public tunnel URL)
python server.py --transport http --host 127.0.0.1 --port 8765 --allowed-roots "D:\Coding" --auth-token "my-secret-token"
```

Verify locally that the server is up:
```powershell
curl http://127.0.0.1:8765/health
```
Expected response: `{"status": "ok", "server": "gemini-local-workspace", ...}`.

#### Step 2: Expose port `8765` over HTTPS

- **Option A — Using `ngrok` (fixed free dev domain):**
  1. Install [ngrok](https://ngrok.com/) and add your authtoken (`ngrok config add-authtoken <YOUR_TOKEN>`).
  2. In a second Terminal window, start the tunnel:
     ```powershell
     ngrok http 8765
     ```
  3. Copy the HTTPS forwarding URL shown by ngrok (e.g., `https://<your-domain>.ngrok-free.dev`).
  4. *Free plan notes* ([ngrok Free Plan Limits](https://ngrok.com/docs/pricing-limits/free-plan-limits)): includes 1 static dev domain, 1 GB outbound data/month, 20,000 HTTP requests/month, up to 3 online endpoints, and no session timeout.

- **Option B — Using `tunnl.gg` (no extra install, uses built-in `ssh`):**
  ```powershell
  # Quick random URL (no account needed)
  ssh -t -R 80:127.0.0.1:8765 proxy.tunnl.gg

  # Stable URL tied to your SSH key (free account on tunnl.gg)
  ssh -t -R 80:127.0.0.1:8765 stable@proxy.tunnl.gg
  ```
  *Free plan notes* ([tunnl.gg](https://tunnl.gg/guides/ngrok-free-plan-limits)): 5 GB/day per IP, sessions close after 2 hours idle or 24 hours total (reconnecting with `stable@` keeps the same URL).

- **Option C — Using Cloudflare Tunnel (`cloudflared`):**
  ```powershell
  cloudflared tunnel --url http://127.0.0.1:8765
  ```

#### Step 3: Add the MCP server to Gemini Web
Per [Google Help](https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DDesktop):
1. Open `gemini.google.com` on desktop.
2. Go to **Settings → Connected Apps** (or **Personal Intelligence → Connected Apps**) → **Custom apps → Add a custom app**.
3. Enter your MCP endpoint URL:
   - Without `--auth-token`: `https://<your-tunnel-domain>/mcp`
   - With `--auth-token`: `https://<your-tunnel-domain>/mcp/my-secret-token`
4. Click **Next** to finish. In chat, type `@` to select your connected app.

### 4. Monitoring Activity on the Local Dashboard

While the server is running in HTTP mode, open your local browser at:
```text
http://127.0.0.1:8765/dashboard
```

What you can inspect in real time (via Server-Sent Events, no refresh needed):
- **Header & KPI counters:** Active `workspace`, configured `ALLOWED_ROOTS`, SQLite DB path, and live counts for **READ**, **WRITE**, **EXEC**, and **ERROR**.
- **SQLite persistence & pagination:** All requests are persisted locally in `data/activity_monitor.db` (configurable via `--db-path` or `MCP_DB_PATH`, or `:memory:` to disable) with server-side pagination (`25 / 50 / 100` rows per page), category filters, and full-history search.
- **Color-coded activity stream:** Filter by category (`ALL`, `READ`, `WRITE`, `EXEC`, `WORKSPACE`, `ERROR`) or search by filename, command, or tool name.
- **Request detail panel:** Click any row to inspect the exact **input arguments**, colorized **unified diff** (green `+` / red `-`) for every file change, and `exit_code` + `stdout`/`stderr` for terminal commands.
- **Local-only security:** `/dashboard`, `/api/events`, `/api/events/stream`, and `/api/events/clear` are strictly restricted to direct `localhost` requests and return `403 Forbidden` if accessed through ngrok, `tunnl.gg`, or any reverse proxy (`X-Forwarded-For` / `CF-Connecting-IP`).

### 5. Connecting to Gemini CLI (`stdio` Mode)

```powershell
# Automatic setup (backs up ~/.gemini/settings.json before updating)
python setup_gemini.py --mode stdio --allowed-roots "D:\Coding"
```
Restart Gemini CLI and run `/mcp list` to confirm all 15 tools are ready.

### 6. Running Tests

```powershell
python -m unittest discover -s tests -v
```

---

<a id="tiếng-việt"></a>
## Tiếng Việt

MCP Server chạy hoàn toàn trên máy local (thuần Python 3.10+, **không cần cài thêm thư viện ngoài**), cho phép **Gemini Web** và **Gemini CLI** kết nối tới máy tính của bạn, đọc/chỉnh sửa mã nguồn trong bất kỳ thư mục nào bạn chỉ định trong prompt, tự động nạp `AGENTS.md` / `GEMINI.md` / `CLAUDE.md`, sử dụng các skill cài sẵn như [CodeGraph](https://terminalskills.io/skills/codegraph) (`codegraph`) hay [REA](https://www.mdskills.ai/skills/rea) (`rea`), và theo dõi trực tiếp mọi thao tác qua **Local Activity Dashboard**.

### 1. Tính năng chính

- **Quản lý thư mục động & thao tác mã nguồn an toàn:**
  - `set_workspace` / `get_workspace`: Chuyển thư mục dự án trực tiếp theo đường dẫn trong prompt; tự động đọc `AGENTS.md` / `GEMINI.md` / `CLAUDE.md` ở thư mục gốc và quét sẵn các skill + cấu hình MCP trong dự án. Hỗ trợ `--allowed-roots` (`MCP_ALLOWED_ROOTS`) để giới hạn phạm vi thư mục.
  - `list_directory`, `read_file`, `search_code`: Duyệt cây thư mục, đọc file kèm số dòng, tìm kiếm text/regex (ưu tiên `ripgrep`, fallback Python thuần; tự bỏ qua `.git`, `.codegraph`, `node_modules` và các file lock lớn).
  - `edit_file`, `multi_edit_file`, `write_file`, `delete_file`: Sửa code chính xác (1 đoạn hoặc nhiều đoạn trong 1 lần gọi), giữ nguyên kiểu xuống dòng `CRLF`/`LF` của file gốc, trả về unified diff và chống path traversal.
- **Sử dụng skill cài sẵn theo 3 lớp (`codegraph`, `rea`, v.v.):**
  1. **Đọc `SKILL.md`:** `discover_skills` và `read_skill` quét thư mục skill trong dự án và global (`.agents/skills`, `.gemini/skills`, `.claude/skills`, `.cursor/skills`, `skills/`), đồng thời expose qua MCP Resources (`skill://<name>`).
  2. **Chạy Terminal & CLI:** `invoke_skill_cli` và `run_terminal_command` chạy CLI của skill, script đi kèm, lệnh `git`, bộ test với đầu ra UTF-8 và tùy chọn `shell` (`auto`, `cmd`, `powershell`, `bash`).
  3. **Cầu nối MCP-to-MCP:** `discover_project_mcps`, `list_downstream_mcp_tools`, `call_downstream_mcp_tool`, `close_downstream_mcp` khởi chạy và giữ phiên với các MCP server con qua stdio (như `codegraph serve --mcp` hoặc các server trong `.mcp.json`).
- **Local Activity Dashboard trực quan:** Theo dõi real-time tại `http://127.0.0.1:8765/dashboard` (khóa chỉ xem trên máy local) để kiểm soát chính xác Gemini đang đọc file nào, sửa đoạn nào, hay chạy lệnh gì.

### 2. Yêu cầu hệ thống

- **Python 3.10+** (không cần `pip install`).
- Nếu dùng với **Gemini Web**: cần 1 công cụ tunnel HTTPS như [ngrok](https://ngrok.com/), [tunnl.gg](https://tunnl.gg/ngrok-alternative) (dùng sẵn `ssh`), hoặc Cloudflare Tunnel (`cloudflared`).
- Nếu dùng với **Gemini CLI**: cài sẵn [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/).

### 3. Cách chạy MCP Server & kết nối với Gemini Web

#### Bước 1: Khởi chạy MCP server ở chế độ Streamable HTTP
Mở PowerShell / Terminal tại thư mục `gemini-local-mcp` và chạy (nên luôn truyền `--allowed-roots` để khóa phạm vi thư mục, và thêm `--auth-token` nếu muốn tăng bảo mật):

```powershell
# Chạy cơ bản (khuyên dùng kèm --allowed-roots)
python server.py --transport http --host 127.0.0.1 --port 8765 --allowed-roots "D:\Coding"

# Chạy kèm mã bí mật bảo vệ đường dẫn tunnel
python server.py --transport http --host 127.0.0.1 --port 8765 --allowed-roots "D:\Coding" --auth-token "chuoi-bi-mat"
```

Kiểm tra nhanh ở cửa sổ Terminal khác:
```powershell
curl http://127.0.0.1:8765/health
```
Nếu trả về `{"status": "ok", "server": "gemini-local-workspace", ...}` là server đã chạy thành công.

#### Bước 2: Mở tunnel HTTPS trỏ vào cổng `8765`

- **Cách A — Dùng `ngrok` (có 1 domain cố định miễn phí):**
  1. Cài đặt [ngrok](https://ngrok.com/) và thêm authtoken (`ngrok config add-authtoken <TOKEN_CUA_BAN>`).
  2. Mở cửa sổ Terminal thứ hai và chạy:
     ```powershell
     ngrok http 8765
     ```
  3. Lấy địa chỉ HTTPS ngrok trả về (ví dụ: `https://<ten-cua-ban>.ngrok-free.dev`).
  4. *Lưu ý gói Free* ([ngrok Free Plan Limits](https://ngrok.com/docs/pricing-limits/free-plan-limits)): có 1 dev domain cố định, 1 GB dữ liệu ra/tháng, 20.000 HTTP request/tháng, tối đa 3 endpoint đồng thời và không giới hạn thời gian phiên.

- **Cách B — Dùng `tunnl.gg` (không cần cài thêm phần mềm, dùng sẵn `ssh`):**
  ```powershell
  # Chạy nhanh URL ngẫu nhiên (không cần tài khoản)
  ssh -t -R 80:127.0.0.1:8765 proxy.tunnl.gg

  # Giữ nguyên 1 URL cố định gắn SSH key (tài khoản miễn phí trên tunnl.gg)
  ssh -t -R 80:127.0.0.1:8765 stable@proxy.tunnl.gg
  ```
  *Lưu ý gói Free* ([tunnl.gg](https://tunnl.gg/guides/ngrok-free-plan-limits)): 5 GB/ngày mỗi IP; phiên tự ngắt sau 2 giờ nhàn rỗi hoặc 24 giờ liên tục (nối lại bằng `stable@` vẫn giữ nguyên URL).

- **Cách C — Dùng Cloudflare Tunnel (`cloudflared`):**
  ```powershell
  cloudflared tunnel --url http://127.0.0.1:8765
  ```

#### Bước 3: Thêm MCP vào Gemini Web
Theo [hướng dẫn của Google](https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DDesktop):
1. Mở `gemini.google.com` trên máy tính.
2. Vào **Settings → Connected Apps** (hoặc *Personal Intelligence → Connected Apps*) → mục **Custom apps → Add a custom app**.
3. Dán URL MCP của bạn:
   - Nếu không bật `--auth-token`: `https://<domain-tunnel>/mcp`
   - Nếu có bật `--auth-token`: `https://<domain-tunnel>/mcp/chuoi-bi-mat`
4. Nhấn **Next** để hoàn tất. Khi chat, gõ `@` để chọn MCP vừa kết nối.

### 4. Xem thông tin hoạt động trên Local Activity Dashboard

Khi server đang chạy ở chế độ HTTP, mở trình duyệt ngay trên máy bạn và truy cập:
```text
http://127.0.0.1:8765/dashboard
```

Dashboard cập nhật **real-time** (không cần tải lại trang) và hiển thị đầy đủ:
- **Thanh trạng thái & thẻ thống kê:** Thư mục `workspace` đang mở, danh sách `ALLOWED_ROOTS`, đường dẫn file SQLite, và tổng số lượt **READ (Đọc)**, **WRITE (Sửa/Ghi)**, **EXEC (Chạy lệnh)** và **ERROR**.
- **Lưu bền vững vào SQLite & phân trang:** Mọi request được lưu vào `data/activity_monitor.db` (tùy chỉnh bằng `--db-path` hoặc `MCP_DB_PATH`, hoặc `:memory:` nếu không muốn lưu ra đĩa), hỗ trợ phân trang phía server (`25 / 50 / 100` dòng/trang), lọc theo nhóm và tìm kiếm trên toàn bộ lịch sử.
- **Bộ lọc & tìm kiếm nhanh:** Lọc theo từng nhóm hành động hoặc tìm theo đường dẫn file, tên lệnh terminal, tên tool.
- **Khung chi tiết từng request:** Bấm vào bất kỳ dòng nào để xem đầy đủ **tham số đầu vào**, **unified diff tô màu xanh/đỏ** khi sửa file, và `exit_code` + `stdout`/`stderr` khi chạy lệnh terminal.
- **Bảo mật chỉ xem nội bộ:** Các đường dẫn `/dashboard`, `/api/events`, `/api/events/stream`, `/api/events/clear` bị khóa chỉ cho phép truy cập trực tiếp từ `localhost` và tự trả về `403 Forbidden` nếu có ai truy cập từ link ngrok/tunnel bên ngoài.

### 5. Kết nối với Gemini CLI (Chế độ `stdio`)

```powershell
# Tự động sao lưu ~/.gemini/settings.json và thêm cấu hình
python setup_gemini.py --mode stdio --allowed-roots "D:\Coding"
```
Khởi động lại Gemini CLI và gõ `/mcp list` để xác nhận 15 tool đã sẵn sàng.

### 6. Chạy bộ kiểm thử tự động

```powershell
python -m unittest discover -s tests -v
```
