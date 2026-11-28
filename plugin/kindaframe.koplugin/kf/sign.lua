--[[--
Request signing for away mode (server: kindaframe/public.py). The key never travels:

    X-KF-Time: <unix seconds>
    X-KF-Sig:  hex(HMAC-SHA256(key, canonical))
    canonical = "GET\n" .. path .. "?" .. query .. "\n" .. time

The HMAC function is injected (on the device: KOReader's ffi/sha2), so this module stays pure.
--]]

local M = {}

--- "/frame.png?w=1&h=2" from "https://host/frame.png?w=1&h=2"
function M.path_query(url)
    local pq = url:match("^https?://[^/]+(/.*)$") or "/"
    if not pq:find("?", 1, true) then pq = pq .. "?" end
    return pq
end

function M.canonical(method, url, ts)
    return method:upper() .. "\n" .. M.path_query(url) .. "\n" .. tostring(ts)
end

--- @param hmac_hex function(key, message) -> lowercase hex digest
function M.headers(hmac_hex, key, url, ts)
    return { ["X-KF-Time"] = tostring(ts), ["X-KF-Sig"] = hmac_hex(key, M.canonical("GET", url, ts)) }
end

return M
