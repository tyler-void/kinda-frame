--[[--
Request URL building and child-process result protocol (contracts/frame-api.md).

The download runs in a forked child; it reports back over a pipe with one short line:
  "HTTP <code>"   the request completed with that status (body is in the .part file)
  "ERR <message>" the request failed (DNS, connect, timeout, ...)
  followed by " wake=<X-Frame-Wake>" when the server sent one, then " @<route>".

Pure: no KOReader imports (unit-tested in spec/request_spec.lua).
--]]

local M = {}

function M.valid_base(url)
    return type(url) == "string" and url:match("^http://[^/%s]+") ~= nil
end

M.ORIENTS = { portrait = true, left = true, right = true }

--- Append w, h, (optionally) batt and orient to the configured URL, keeping any existing query.
-- orient: "portrait" (default, not sent), "left" (resting on its left edge), "right".
function M.build_url(base, w, h, batt, orient)
    local q = string.format("w=%d&h=%d", w, h)
    if batt then q = q .. string.format("&batt=%d", math.max(0, math.min(100, math.floor(batt)))) end
    if orient and orient ~= "portrait" and M.ORIENTS[orient] then q = q .. "&orient=" .. orient end
    local sep = base:find("?", 1, true) and "&" or "?"
    return base .. sep .. q
end

--- route: optional "home" | "away" (which server answered / was tried last)
-- wake: optional X-Frame-Wake header value (digits and commas, or "none"; anything else is dropped)
function M.encode_result(code, err, route, wake)
    local r = route and (" @" .. route) or ""
    if code then
        local w = ""
        if type(wake) == "string" and (wake == "none" or wake:match("^[%d,]+$")) then w = " wake=" .. wake end
        return "HTTP " .. tostring(code) .. w .. r
    end
    return "ERR " .. (tostring(err or "unknown"):gsub("[\r\n]", " ")) .. r
end

--- @return outcome, detail, route, wake   outcome is "ok" | "http_<code>" | "unreachable" | "timeout"
function M.classify(line)
    if type(line) ~= "string" or line == "" then return "unreachable", "no result from child" end
    local route = line:match(" @(%a+)$")
    line = line:gsub(" @%a+$", "")
    local code = line:match("^HTTP (%d+)")
    if code then
        local wake = line:match(" wake=([%w,]+)$")
        if code == "200" then return "ok", nil, route, wake end
        return "http_" .. code, nil, route
    end
    local err = line:match("^ERR (.*)$") or line
    if err:lower():find("timeout", 1, true) then return "timeout", err, route end
    return "unreachable", err, route
end

return M
