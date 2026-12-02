--[[--
kinda-frame: show a fresh server-rendered frame on KOReader's sleep screen.

Sleep path (specs/001-sleep-screen-frame/plan.md "Design Notes", data-model state machine):
  onSuspend  KOReader has already queued the saved frame (current.png), so sleep looks instant.
             We bump the generation, snapshot Wi-Fi, bring it up quietly if needed (no UI),
             and poll until connected.
  fetch      A forked child downloads to current.png.part (KOReader's UI loop never blocks);
             the parent polls it and kills it at the deadline.
  accept     Validate (HTTP 200, PNG signature, IHDR == screen size); identical bytes -> "unchanged".
             Otherwise fsync + rename over current.png.
  redraw     Only if still asleep (generation unchanged and Device.screen_saver_mode): swap the
             ImageWidget inside KOReader's own ScreenSaverWidget (never close it; proven in M1b),
             repaint, wait for the EPDC, hold ~1 s.
  finish     Exactly once per attempt: kill the child if alive, restore Wi-Fi, write one log line.
  onResume   Bump the generation (cancels pending steps and any late redraw) and finish("cancelled_wake").

The device suspends on powerd's own schedule (about 60 s SCREEN SAVER + READY TO SUSPEND).
We never ask for more time; we only guarantee nothing is in flight after the effective budget.

Timed refresh while asleep (kind "timer"): every frame response says when to wake next
(X-Frame-Wake, kf/wake.lua). We register the next one with KOReader's own WakeupMgr, which
hands it to powerd (`rtcWakeup`) when the device enters READY TO SUSPEND. On the RTC wake,
KOReader checks ~15 s later that powerd is still in SCREEN SAVER (a user wake goes ACTIVE and
is ignored) and runs our task.
  An RTC wake leaves powerd in SCREEN SAVER, and wifid only powers the radio back up on a full
  resume: it ignores even an enable 0/1 toggle (device-probe 2026-12-02). So the task asks powerd
  for a real wake (`wakeUp`): KOReader resumes (onResume), Wi-Fi reconnects in seconds, and as
  soon as it is connected we press the power button (`powerButton`). That is an ordinary sleep:
  the saved frame shows, the usual attempt fetches and redraws (logged kind=timer), and the next
  wake is registered. Cost: the book page is on screen for a few seconds.
Re-planned on every suspend, so a missed or stale alarm can't break the chain.
--]]

local Device = require("device")
local InfoMessage = require("ui/widget/infomessage")
local InputDialog = require("ui/widget/inputdialog")
local NetworkMgr = require("ui/network/manager")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local ffi = require("ffi")
local ffiutil = require("ffi/util")
local logger = require("logger")
local time = require("ui/time")
local _ = require("gettext")
local T = ffiutil.template
local Screen = Device.screen

local away = require("kf/away")
local budget = require("kf/budget")
local content = require("kf/content")
local fetchlog = require("kf/fetchlog")
local pngcheck = require("kf/pngcheck")
local req = require("kf/request")
local Session = require("kf/session")
local sign = require("kf/sign")
local wake = require("kf/wake")

-- Paths are module-level upvalues so the dev-machine harness (spec/main_spec.lua) can redirect them.
local BASE, CURRENT, PART, LOGFILE, AWAY_CONF
local function set_base(dir)
    BASE = dir
    CURRENT = BASE .. "/current.png"
    PART = CURRENT .. ".part"
    LOGFILE = BASE .. "/kindaframe.log"
    AWAY_CONF = BASE .. "/away.conf"
end
set_base("/mnt/us/kinda-frame")
local POLL_S = 0.25
local RESUME_WAIT_S = 10 -- powerd must answer `wakeUp` with a resume within this
local CONNECT_WAIT_S = 20 -- book page on screen at most this long before we go back to sleep

--- Attempts made while the device sleeps: they redraw, and a wake cancels them.
local function asleep_kind(kind) return kind == "sleep" or kind == "timer" end
local SETTLE_S = 1 -- hold after a redraw so we never suspend mid-refresh (R5)

local function setting(key, default)
    local v = G_reader_settings:readSetting("kindaframe_" .. key)
    if v == nil then return default end
    return v
end

local function save(key, value) G_reader_settings:saveSetting("kindaframe_" .. key, value) end

local function safe(fn, ...)
    local ok, v = pcall(fn, ...)
    return ok and v or nil
end

local function wifi_is_on() return safe(NetworkMgr.isWifiOn, NetworkMgr) and true or false end
local function wifi_connected() return safe(NetworkMgr.isConnected, NetworkMgr) and true or false end

local function battery()
    return safe(function() return Device:getPowerDevice():getCapacity() end)
end

local function read_all(path)
    local f = io.open(path, "rb")
    if not f then return nil end
    local d = f:read("*a")
    f:close()
    return d
end

--- HMAC-SHA256 hex via KOReader's own ffi/sha2 (pure Lua). Injected into kf/sign.
local function hmac_sha256_hex(key, msg)
    local sha2 = require("ffi/sha2")
    return sha2.hmac(sha2.sha256, key, msg)
end

local function close_fd(fd)
    pcall(function() ffi.C.close(fd) end)
end

local KindaFrame = WidgetContainer:extend{
    name = "kindaframe",
    is_doc_only = false,
}
KindaFrame._set_base = set_base -- test hook only
KindaFrame._hmac = hmac_sha256_hex -- the dev-machine harness swaps in a stub (no ffi/sha2 there)
KindaFrame._sha256 = function(data) return require("ffi/sha2").sha256(data) end
--- Set a powerd property (wakeUp, powerButton). Kindle only; the dev-machine harness swaps in a stub.
KindaFrame._powerd = function(prop, value)
    local h = Device.powerd and Device.powerd.lipc_handle
    if h then
        pcall(h.set_int_property, h, "com.lab126.powerd", prop, value)
    else
        os.execute(string.format("lipc-set-prop -i com.lab126.powerd %s %d >/dev/null 2>&1", prop, value))
    end
end
KindaFrame._json = function() local ok, j = pcall(require, "rapidjson"); return ok and j or require("json") end

function KindaFrame:init()
    self.session = Session.new(function() return time.to_s(time.monotonic()) end)
    os.remove(PART) -- leftover from an interrupted attempt
    -- One stable function per instance: WakeupMgr removes tasks by callback identity.
    self._wake_cb = function() self:onTimedWake() end
    self.ui.menu:registerToMainMenu(self)
end

-- ---------------------------------------------------------------------------
-- Logging
-- ---------------------------------------------------------------------------

function KindaFrame:log(fields)
    local line = fetchlog.format(os.date("%Y-%m-%dT%H:%M:%S"), fields)
    logger.info("kindaframe:", line)
    pcall(fetchlog.append, LOGFILE, line)
end

-- ---------------------------------------------------------------------------
-- Sleep / wake events
-- ---------------------------------------------------------------------------

function KindaFrame:onSuspend()
    -- A manual "Fetch now" still running when the device sleeps is abandoned first.
    local a = self.session:active()
    if a then self:finish("cancelled_sleep") end
    -- The sleep that ends a timed wake (ours, or the user pressing power meanwhile) is logged as such.
    local kind = self._timed and "timer" or "sleep"
    self._timed = nil
    local gen = self.session:on_suspend()
    pcall(self.planWake, self)
    local ok, err = pcall(self.startAttempt, self, gen, kind)
    if not ok then
        logger.warn("kindaframe: startAttempt failed:", err)
        self:finish("error", { detail = err })
    end
end

function KindaFrame:onResume()
    self.session:on_resume()
    local t = self._timed
    if t and not t.resumed then -- the resume we asked powerd for: wait for Wi-Fi, then sleep again
        t.resumed = true
        t.deadline = time.to_s(time.monotonic()) + CONNECT_WAIT_S
        self:pollTimedConnect(t)
        return
    end
    local a = self.session:active()
    if a and asleep_kind(a.kind) then
        -- detail = how far it got (connecting / fetching / settling: a frame may already be saved)
        self:finish("cancelled_wake", { detail = a.state })
        os.remove(PART)
    end
end

function KindaFrame:onCloseWidget()
    -- Plugin instance torn down (e.g. switching file browser <-> reader): never leave a child or Wi-Fi behind.
    if self.session and self.session:active() then self:finish("cancelled_close") end
    -- This instance is going away: its task must not fire into a dead plugin (the next one re-plans).
    if Device.wakeup_mgr and self._wake_cb then pcall(Device.wakeup_mgr.removeTasks, Device.wakeup_mgr, nil, self._wake_cb) end
end

-- ---------------------------------------------------------------------------
-- Timed refresh while asleep
-- ---------------------------------------------------------------------------

--- Register the next wake with KOReader's WakeupMgr (replacing ours). @return epoch|nil
function KindaFrame:planWake()
    local mgr = Device.wakeup_mgr
    if not mgr then return nil end -- not a Kindle/Kobo with WakeupMgr: sleep refresh only
    mgr:removeTasks(nil, self._wake_cb)
    if not setting("enabled", false) then return nil end
    local now = os.time()
    local delay, at = wake.next_delay(setting("wake_at"), now)
    if not delay then
        save("next_wake", nil)
        return nil
    end
    mgr:addTask(delay, self._wake_cb)
    save("next_wake", at)
    return at
end

--- WakeupMgr task: the RTC woke us and powerd is still in SCREEN SAVER.
function KindaFrame:onTimedWake()
    -- Not inline: WakeupMgr removes the head task right after this returns, and onSuspend re-plans.
    UIManager:scheduleIn(0, function()
        if not Device.screen_saver_mode then return end -- the user woke it meanwhile
        if self.session:active() or not setting("enabled", false) then return end
        local t = {}
        self._timed = t
        logger.info("kindaframe: timed wake, asking powerd for a full wake (Wi-Fi only resumes then)")
        self._powerd("wakeUp", 1)
        UIManager:scheduleIn(RESUME_WAIT_S, function()
            if self._timed == t and not t.resumed then
                self._timed = nil
                self:log{ outcome = "error", kind = "timer", detail = "powerd did not resume" }
            end
        end)
    end)
end

--- After our wakeUp: sleep again as soon as Wi-Fi is connected (or off by choice, or too slow).
function KindaFrame:pollTimedConnect(t)
    if self._timed ~= t then return end -- the user pressed power meanwhile: onSuspend took over
    if wifi_connected() or not wifi_is_on() or time.to_s(time.monotonic()) >= t.deadline then
        -- Still flagged: the onSuspend this triggers runs the attempt as kind=timer.
        self._powerd("powerButton", 1)
        return
    end
    UIManager:scheduleIn(POLL_S, self.pollTimedConnect, self, t)
end

-- ---------------------------------------------------------------------------
-- Attempt lifecycle
-- ---------------------------------------------------------------------------

--- Where to fetch from: the home URL (menu) and/or the away URL (away.conf), last-good first.
-- only: "away" to force the away route (menu: Test away connection).
function KindaFrame:routes(only)
    local list = {}
    local home = setting("server_url")
    if only ~= "away" and req.valid_base(home) then list[#list + 1] = { name = "home", url = home } end
    local conf = away.read(AWAY_CONF)
    if conf then list[#list + 1] = { name = "away", url = conf.url, key = conf.key } end
    return away.order(list, setting("last_route"))
end

function KindaFrame:startAttempt(gen, kind, only)
    if asleep_kind(kind) and not setting("enabled", false) then
        return -- disabled: the saved frame is shown, nothing else happens (no log spam on every sleep)
    end
    local routes = self:routes(only)
    if #routes == 0 then
        return self:log{ outcome = only == "away" and "skipped_no_away" or "skipped_no_url", kind = kind }
    end

    local eff
    if asleep_kind(kind) then
        local window = setting("window_s", budget.DEFAULT_WINDOW)
        eff = budget.effective(setting("budget_s"), window, setting("margin_s", budget.DEFAULT_MARGIN))
        if not eff then return self:log{ outcome = "skipped_no_window", kind = kind } end
    else
        eff = budget.clamp(setting("budget_s"))
    end

    local before = wifi_is_on()
    local a = self.session:begin(gen, eff, { kind = kind, wifi_before = before, turned_on = false, routes = routes })
    if not a then return end
    if not before then
        -- Quiet path: on Kindle this is just `wifid enable 1`, no "Scanning..." pop-ups over the sleep screen (R3).
        NetworkMgr:restoreWifiAsync()
        a.turned_on = true
    end
    a.state = "connecting"
    self:pollConnect(gen)
end

function KindaFrame:stale(gen)
    local a = self.session:active()
    return not a or a.gen ~= gen or (asleep_kind(a.kind) and not self.session:is_current(gen))
end

function KindaFrame:pollConnect(gen)
    if self:stale(gen) then return end
    if self.session:expired() then return self:finish("timeout", { detail = "wifi" }) end
    if wifi_connected() then
        local ok, err = pcall(self.startFetch, self, gen)
        if not ok then self:finish("error", { detail = err }) end
        return
    end
    UIManager:scheduleIn(POLL_S, self.pollConnect, self, gen)
end

function KindaFrame:startFetch(gen)
    local a = self.session:active()
    os.remove(PART)
    a.w, a.h = Screen:getWidth(), Screen:getHeight()
    local limit = math.max(1, math.floor(self.session:remaining()))
    local batt, orient = battery(), setting("orient", "portrait")

    -- Build every attempt in the parent (signing included); the child just performs them in order.
    local plan = {}
    for i, r in ipairs(a.routes) do
        local full = req.build_url(r.url, a.w, a.h, batt, orient)
        local headers
        if r.key then headers = sign.headers(self._hmac, r.key, full, os.time()) end
        -- With a second route, the first gets at most 5 s so a dead home server can't eat the budget.
        local t = (#a.routes > 1 and i == 1) and math.min(5, math.max(1, math.floor(limit / 2))) or nil
        plan[#plan + 1] = { name = r.name, url = full, headers = headers, timeout = t }
    end

    local pid, fd = ffiutil.runInSubProcess(function(_pid, wfd)
        -- Child process: blocking I/O is fine here. Everything it needs is captured above.
        local socketutil = require("socketutil") -- also patches socket.tcp to honour the timeouts
        local started = os.time()
        local line
        for _i, p in ipairs(plan) do
            local left = math.max(1, limit - (os.time() - started))
            local t = math.min(p.timeout or left, left)
            socketutil:set_timeout(t, t)
            local fh = io.open(PART, "wb")
            if not fh then
                line = req.encode_result(nil, "cannot open " .. PART, p.name)
                break
            end
            local is_https = p.url:match("^https://") ~= nil
            local client = is_https and require("ssl.https") or require("socket.http")
            local reqt = { url = p.url, method = "GET", headers = p.headers, sink = socketutil.file_sink(fh) }
            if not is_https then reqt.redirect = false end
            local ok, r, code, hdrs = pcall(client.request, reqt)
            if not ok then r, code = nil, r end
            local wk = type(hdrs) == "table" and hdrs["x-frame-wake"] or nil -- luasocket lowercases names
            line = (r == nil) and req.encode_result(nil, code, p.name) or req.encode_result(code, nil, p.name, wk)
            if r ~= nil and code == 200 then break end
        end
        ffiutil.writeToFD(wfd, line or req.encode_result(nil, "no route"), true)
    end, true)

    if not pid then return self:finish("error", { detail = fd }) end
    a.pid, a.fd, a.state = pid, fd, "fetching"
    self:pollFetch(gen)
end

function KindaFrame:pollFetch(gen)
    if self:stale(gen) then return end
    local a = self.session:active()
    if a.pid and ffiutil.isSubProcessDone(a.pid) then
        local line = ffiutil.readAllFromFD(a.fd) -- child exited: EOF is immediate; closes fd
        a.pid, a.fd = nil, nil
        local ok, err = pcall(self.accept, self, gen, line)
        if not ok then
            os.remove(PART)
            self:finish("error", { detail = err })
        end
        return
    end
    if self.session:expired() then
        os.remove(PART)
        return self:finish("timeout", { detail = "download" })
    end
    UIManager:scheduleIn(POLL_S, self.pollFetch, self, gen)
end

function KindaFrame:accept(gen, line)
    local a = self.session:active()
    local outcome, detail, route, wk = req.classify(line)
    a.route = route
    local sched = wake.parse(wk, os.time())
    if sched then save("wake_at", sched) end
    if outcome ~= "ok" then
        os.remove(PART)
        return self:finish(outcome, { detail = detail })
    end
    if route then save("last_route", route) end
    local ok, why = pngcheck.check_file(PART, a.w, a.h)
    if not ok then
        os.remove(PART)
        return self:finish("invalid", { detail = why })
    end
    local data = read_all(PART) or ""
    a.bytes = #data
    if data == read_all(CURRENT) then
        os.remove(PART)
        return self:finish("unchanged") -- same frame: no second flash
    end

    local f = io.open(PART, "rb")
    if f then ffiutil.fsyncOpenedFile(f); f:close() end
    local renamed, err = os.rename(PART, CURRENT)
    if not renamed then
        os.remove(PART)
        return self:finish("error", { detail = err })
    end

    if not asleep_kind(a.kind) then return self:finish("new_frame") end
    if not (self.session:is_current(gen) and Device.screen_saver_mode) then
        return self:finish("new_frame", { detail = "saved; awake, no redraw" })
    end
    local redrawn, rwhy = self:redraw()
    a.state = "settling"
    UIManager:scheduleIn(SETTLE_S, function()
        if self.session:active() == a then
            -- NB: not `redrawn and nil or ...` (that idiom always yields the right-hand side when the middle is nil)
            local detail
            if not redrawn then detail = "no redraw: " .. tostring(rwhy) end
            self:finish("new_frame", { detail = detail })
        end
    end)
end

--- Swap the image inside KOReader's own sleep-screen widget (research R5, M1b).
-- Never closes the widget: ScreenSaverWidget:onCloseWidget would run Screensaver:cleanup()
-- and repaint the whole screen (the book) mid-sleep.
function KindaFrame:redraw()
    local Screensaver = require("ui/screensaver")
    local ssw = Screensaver.screensaver_widget
    local frame = ssw and ssw[1]
    local old = frame and frame[1]
    if not (old and old.file) then
        return false, "sleep screen is not a plain image (" .. tostring(old and old.name) .. ")"
    end
    local ImageWidget = require("ui/widget/imagewidget")
    frame[1] = ImageWidget:new{
        file = CURRENT, file_do_cache = false,
        width = Screen:getWidth(), height = Screen:getHeight(),
        scale_factor = 0, alpha = true,
    }
    ssw.widget = frame[1]
    old:free()
    UIManager:setDirty(ssw, function() return "full", frame.dimen end)
    UIManager:forceRePaint()
    UIManager:waitForVSync()
    return true
end

function KindaFrame:killChild(a)
    if a.pid then
        local pid = a.pid
        ffiutil.terminateSubProcess(pid)
        -- Reap the zombie a bit later (SIGKILL is asynchronous).
        UIManager:scheduleIn(1, function() ffiutil.isSubProcessDone(pid) end)
        a.pid = nil
    end
    if a.fd then
        close_fd(a.fd)
        a.fd = nil
    end
end

function KindaFrame:finish(outcome, extra)
    local a = self.session:finish(outcome)
    if not a then return end
    self:killChild(a)
    if a.turned_on then
        pcall(NetworkMgr.turnOffWifi, NetworkMgr) -- we switched it on, so switch it off again (D7)
    end
    -- The server may have sent a new schedule; a timed wake also needs its successor.
    local ok_plan, next_at = pcall(self.planWake, self)
    if not ok_plan then next_at = nil end
    local fields = {
        kind = a.kind, outcome = outcome, ms = a.ms, bytes = a.bytes, route = a.route,
        wifi_before = a.wifi_before,
        -- What we left it as: off if we had to turn it on, otherwise untouched.
        wifi_after = (not a.turned_on) and wifi_is_on() or false,
        detail = extra and extra.detail,
        next_wake = next_at and os.date("%d.%H:%M", next_at) or nil,
    }
    self:log(fields)
    save("last", fields.outcome .. (fields.detail and (" (" .. tostring(fields.detail) .. ")") or "")
        .. " @ " .. os.date("%H:%M:%S"))
    if a.kind == "manual" then
        UIManager:show(InfoMessage:new{
            text = T(_("Kinda Frame: %1"), outcome == "new_frame" and _("new frame saved")
                or outcome == "unchanged" and _("frame unchanged") or outcome),
            timeout = 3,
        })
    end
end

-- ---------------------------------------------------------------------------
-- Menu (FR-020)
-- ---------------------------------------------------------------------------

function KindaFrame:fetchNow(only)
    if self.session:active() then
        UIManager:show(InfoMessage:new{ text = _("Kinda Frame: a fetch is already running."), timeout = 2 })
        return
    end
    local ok, err = pcall(self.startAttempt, self, self.session.gen, "manual", only)
    if not ok then self:finish("error", { detail = err }) end
end

-- ---------------------------------------------------------------------------
-- Frame content page (server settings, GET/POST /api/settings; server: device_api.py)
-- ---------------------------------------------------------------------------

local API_TIMEOUT_S = 25 -- whole request, all routes
local API_HOME_S = 4 -- the home server either answers quickly or isn't there (away from home)

--- Call the server's API over the same routes as the frame (home first, then away, signed).
-- Runs in a forked child like the frame fetch; `done(code|nil, body_or_error, route)` runs in the UI.
function KindaFrame:apiRequest(method, path, body, done)
    local plan = {}
    local routes = self:routes()
    for i, r in ipairs(routes) do
        local origin = content.origin(r.url)
        if origin then
            local url = origin .. path
            local headers = { ["Content-Type"] = body and "application/json" or nil,
                ["Content-Length"] = body and tostring(#body) or nil }
            if r.key then
                for k, v in pairs(sign.headers(self._hmac, r.key, url, os.time(), method, body and self._sha256(body))) do
                    headers[k] = v
                end
            end
            plan[#plan + 1] = { name = r.name, url = url, headers = headers,
                timeout = (#routes > 1 and i == 1) and API_HOME_S or nil }
        end
    end
    if #plan == 0 then return done(nil, _("Set the server URL or away.conf first.")) end

    local pid, fd = ffiutil.runInSubProcess(function(_pid, wfd)
        local ltn12 = require("ltn12")
        local socketutil = require("socketutil")
        local started = os.time()
        local out
        for _i, p in ipairs(plan) do
            local left = math.max(1, API_TIMEOUT_S - (os.time() - started))
            local t = math.min(p.timeout or left, left)
            socketutil:set_timeout(t, t)
            local sink = {}
            local reqt = { url = p.url, method = method, headers = p.headers, sink = ltn12.sink.table(sink),
                source = body and ltn12.source.string(body) or nil }
            local is_https = p.url:match("^https://") ~= nil
            if not is_https then reqt.redirect = false end
            local ok, r, code = pcall((is_https and require("ssl.https") or require("socket.http")).request, reqt)
            if ok and r ~= nil and type(code) == "number" then
                out = "HTTP " .. code .. " @" .. p.name .. "\n" .. table.concat(sink)
                break
            end
            out = "ERR " .. tostring(ok and code or r):gsub("[\r\n]", " ") .. " @" .. p.name
        end
        ffiutil.writeToFD(wfd, out or "ERR no route", true)
    end, true)
    if not pid then return done(nil, tostring(fd)) end

    local deadline = time.to_s(time.monotonic()) + API_TIMEOUT_S + 2
    local function poll()
        if ffiutil.isSubProcessDone(pid) then
            local code, text, route = content.parse_reply(ffiutil.readAllFromFD(fd))
            if code and route then save("last_route", route) end
            return done(code, text, route)
        end
        if time.to_s(time.monotonic()) > deadline then
            ffiutil.terminateSubProcess(pid)
            UIManager:scheduleIn(1, function() ffiutil.isSubProcessDone(pid) end)
            close_fd(fd)
            return done(nil, "timeout")
        end
        UIManager:scheduleIn(POLL_S, poll)
    end
    poll()
end

--- Decode an API answer. @return table|nil, error
function KindaFrame:apiResult(code, text)
    if not code then return nil, T(_("Server not reachable: %1"), text) end
    local ok, data = pcall(self._json().decode, text)
    if code ~= 200 then
        return nil, (ok and type(data) == "table" and data.error) or T(_("Server answered HTTP %1"), code)
    end
    if not ok or type(data) ~= "table" then return nil, _("Unexpected answer from the server") end
    return data
end

function KindaFrame:openContent()
    local loading = InfoMessage:new{ text = _("Kinda Frame: loading frame content…") }
    UIManager:show(loading)
    self:apiRequest("GET", "/api/settings", nil, function(code, text, route)
        UIManager:close(loading)
        local data, err = self:apiResult(code, text)
        if not data then return UIManager:show(InfoMessage:new{ text = err, timeout = 4 }) end
        self:showContent(data, route)
    end)
end

function KindaFrame:changeContent(patch)
    local body = self._json().encode(patch)
    self:apiRequest("POST", "/api/settings", body, function(code, text, route)
        local data, err = self:apiResult(code, text)
        if not data then
            UIManager:show(InfoMessage:new{ text = err, timeout = 4 })
            return self:openContent() -- show the server's actual state again
        end
        self:showContent(data, route)
    end)
end

function KindaFrame:showContent(data, route)
    local ButtonDialog = require("ui/widget/buttondialog")
    local dialog
    local buttons = {}
    for _r, row in ipairs(content.rows(data)) do
        local brow = {}
        for _b, b in ipairs(row) do
            local patch = b.patch
            brow[#brow + 1] = {
                text = b.text,
                enabled = b.enabled ~= false,
                callback = patch and function()
                    UIManager:close(dialog)
                    self:changeContent(patch)
                end or nil,
            }
        end
        buttons[#buttons + 1] = brow
    end
    buttons[#buttons + 1] = {
        { text = _("Close"), callback = function() UIManager:close(dialog) end },
        { text = _("Close and fetch frame"), callback = function()
            UIManager:close(dialog)
            self:fetchNow()
        end },
    }
    dialog = ButtonDialog:new{ title = content.title(data, route), title_align = "center", buttons = buttons }
    UIManager:show(dialog)
end

function KindaFrame:editUrl(touchmenu_instance)
    local dialog
    dialog = InputDialog:new{
        title = _("Kinda Frame server URL"),
        input = setting("server_url", "http://"),
        description = _("Plain http on your LAN. Use an IP address, not a hostname, e.g. http://192.168.1.50:8787/frame.png"),
        buttons = { {
            { text = _("Cancel"), id = "close", callback = function() UIManager:close(dialog) end },
            { text = _("Save"), is_enter_default = true, callback = function()
                local v = dialog:getInputText():gsub("^%s+", ""):gsub("%s+$", "")
                if not req.valid_base(v) then
                    UIManager:show(InfoMessage:new{ text = _("The URL must start with http://"), timeout = 3 })
                    return
                end
                save("server_url", v)
                UIManager:close(dialog)
                if touchmenu_instance then touchmenu_instance:updateItems() end
            end },
        } },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

local ORIENT_LABELS = {
    { "portrait", _("Portrait (upright)") },
    { "left", _("Landscape, resting on left edge") },
    { "right", _("Landscape, resting on right edge") },
}

function KindaFrame:orientMenu()
    local items = {}
    for _i, o in ipairs(ORIENT_LABELS) do
        local key, label = o[1], o[2]
        items[#items + 1] = {
            text = label,
            radio = true,
            checked_func = function() return setting("orient", "portrait") == key end,
            callback = function()
                if setting("orient", "portrait") == key then return end
                save("orient", key)
                -- Fetch right away so the very next sleep already opens in the new orientation.
                if req.valid_base(setting("server_url")) then self:fetchNow() end
            end,
        }
    end
    return items
end

function KindaFrame:addToMainMenu(menu_items)
    menu_items.kinda_frame = {
        text = _("Kinda Frame"),
        sorting_hint = "more_tools",
        sub_item_table = {
            {
                text = _("Refresh on sleep"),
                checked_func = function() return setting("enabled", false) end,
                callback = function() save("enabled", not setting("enabled", false)) end,
            },
            {
                text_func = function() return T(_("Server URL: %1"), setting("server_url") or _("not set")) end,
                keep_menu_open = true,
                callback = function(touchmenu_instance) self:editUrl(touchmenu_instance) end,
            },
            {
                text_func = function()
                    local cur = setting("orient", "portrait")
                    for _i, o in ipairs(ORIENT_LABELS) do
                        if o[1] == cur then return T(_("Frame orientation: %1"), o[2]) end
                    end
                    return _("Frame orientation")
                end,
                sub_item_table = self:orientMenu(),
            },
            {
                text_func = function() return T(_("Fetch budget: %1 s (tap to change)"), budget.clamp(setting("budget_s"))) end,
                keep_menu_open = true,
                callback = function(touchmenu_instance)
                    local nxt = { [15] = 25, [25] = 40, [40] = 15 }
                    save("budget_s", nxt[budget.clamp(setting("budget_s"))] or budget.DEFAULT_BUDGET)
                    touchmenu_instance:updateItems()
                end,
            },
            {
                text_func = function()
                    return T(_("Sleep window: %1 s, margin %2 s (measured)"),
                        setting("window_s", budget.DEFAULT_WINDOW), setting("margin_s", budget.DEFAULT_MARGIN))
                end,
                enabled_func = function() return false end,
                separator = true,
            },
            {
                text = _("Frame content…"),
                callback = function() self:openContent() end,
            },
            {
                text = _("Fetch now"),
                callback = function() self:fetchNow() end,
            },
            {
                text_func = function()
                    local conf, why = away.read(AWAY_CONF)
                    if conf then
                        return T(_("Away mode: on (%1)"), conf.url:match("^https?://([^/]+)") or "?")
                    end
                    return T(_("Away mode: off (%1)"), why or "no away.conf")
                end,
                enabled_func = function() return false end,
            },
            {
                text = _("Test away connection"),
                enabled_func = function() return away.read(AWAY_CONF) ~= nil end,
                callback = function() self:fetchNow("away") end,
            },
            {
                text_func = function()
                    local at = setting("next_wake")
                    if type(at) == "number" and at > os.time() then
                        return T(_("Next timed refresh: %1"), os.date("%a %H:%M", at))
                    end
                    return _("Next timed refresh: none (set times on the settings page)")
                end,
                enabled_func = function() return false end,
            },
            {
                text = _("Last fetch status"),
                keep_menu_open = true,
                callback = function()
                    local lines = fetchlog.tail(LOGFILE, 8)
                    UIManager:show(InfoMessage:new{
                        text = #lines > 0 and table.concat(lines, "\n") or _("No fetch yet."),
                    })
                end,
            },
        },
    }
end

return KindaFrame
