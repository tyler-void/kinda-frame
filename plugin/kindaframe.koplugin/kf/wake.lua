--[[--
Timed refresh while asleep: the wake schedule (server: kindaframe/wake.py).

The server sends `X-Frame-Wake: <s1>,<s2>,...` (seconds from the response to each of the next
few wake times) or "none". We turn them into epochs of the Kindle's own clock on receipt, so
the device clock's zone or offset never matters, and keep them: if later fetches fail, the
stored list still carries the refresh for a few days.

Pure: no KOReader imports (unit-tested in spec/wake_spec.lua).
--]]

local M = {
    MIN_LEAD = 150, -- powerd takes ~60 s + up to ~67 s to actually suspend; an earlier alarm is useless
    MAX = 24,
}

--- @return table|nil  epochs (sorted), {} for "none", nil when the header is missing or malformed
function M.parse(value, now)
    if type(value) ~= "string" then return nil end
    value = value:gsub("%s", "")
    if value == "none" then return {} end
    if not value:match("^%d+[%d,]*$") then return nil end
    local out = {}
    for s in value:gmatch("%d+") do
        local n = tonumber(s)
        if n and n > 0 and #out < M.MAX then out[#out + 1] = now + n end
    end
    table.sort(out)
    return out
end

--- Seconds until the first stored wake that is at least MIN_LEAD away, and its epoch.
function M.next_delay(list, now, min_lead)
    if type(list) ~= "table" then return nil end
    min_lead = min_lead or M.MIN_LEAD
    for _i, at in ipairs(list) do
        if type(at) == "number" and at - now >= min_lead then return at - now, at end
    end
    return nil
end

return M
