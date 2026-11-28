--[[--
Request signing for away mode (server: kindaframe/public.py). The key never travels:

    X-KF-Time: <unix seconds>
    X-KF-Sig:  hex(HMAC-SHA256(key, canonical))
    canonical = METHOD .. "\n" .. path .. "?" .. query .. "\n" .. time [.. "\n" .. hex(SHA-256(body))]

The body part is only there for requests with a body (POST /api/settings), so a captured request
can't be replayed with a different body.

The HMAC function is injected (on the device: KOReader's ffi/sha2), so this module stays pure.
--]]

local M = {}

--- "/frame.png?w=1&h=2" from "https://host/frame.png?w=1&h=2"
function M.path_query(url)
    local pq = url:match("^https?://[^/]+(/.*)$") or "/"
    if not pq:find("?", 1, true) then pq = pq .. "?" end
    return pq
end

function M.canonical(method, url, ts, body_sha256_hex)
    local c = method:upper() .. "\n" .. M.path_query(url) .. "\n" .. tostring(ts)
    if body_sha256_hex then c = c .. "\n" .. body_sha256_hex end
    return c
end

--- @param hmac_hex function(key, message) -> lowercase hex digest
-- @param method optional, default "GET"; body_sha256_hex: hex SHA-256 of the body, if there is one
function M.headers(hmac_hex, key, url, ts, method, body_sha256_hex)
    return {
        ["X-KF-Time"] = tostring(ts),
        ["X-KF-Sig"] = hmac_hex(key, M.canonical(method or "GET", url, ts, body_sha256_hex)),
    }
end

return M
