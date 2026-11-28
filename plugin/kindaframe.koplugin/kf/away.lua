--[[--
Away mode settings, read from /mnt/us/kinda-frame/away.conf (never typed on the Kindle):

    url=https://frame.example.com/frame.png
    key=<the server's KF_PUBLIC_KEY, 64 hex characters>

Pure: no KOReader imports (unit-tested in spec/away_spec.lua).
--]]

local M = {}

--- Parse away.conf text. Returns {url=, key=} or nil, reason.
function M.parse(text)
    if type(text) ~= "string" or text == "" then return nil, "no away.conf" end
    local conf = {}
    for line in text:gmatch("[^\r\n]+") do
        local k, v = line:match("^%s*([%w_]+)%s*=%s*(.-)%s*$")
        if k and not line:match("^%s*#") then conf[k] = v end
    end
    if not (conf.url and conf.url:match("^https?://[^/%s]+/")) then return nil, "away.conf: url must be http(s)://host/path" end
    if not (conf.key and #conf.key >= 32 and not conf.key:find("%s")) then return nil, "away.conf: key missing or too short" end
    return { url = conf.url, key = conf.key }
end

function M.read(path)
    local f = io.open(path, "r")
    if not f then return nil, "no away.conf" end
    local text = f:read("*a")
    f:close()
    return M.parse(text)
end

--- Route order: the one that worked last first. routes: list of {name=, url=}
function M.order(routes, last)
    if #routes < 2 or routes[1].name == last then return routes end
    local out = {}
    for _i, r in ipairs(routes) do if r.name == last then table.insert(out, 1, r) else out[#out + 1] = r end end
    return out
end

return M
