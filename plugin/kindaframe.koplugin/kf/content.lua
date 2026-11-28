--[[--
"Frame content" page: what the server renders (mode, art, photos, mixed), changed from the Kindle.

The server's GET /api/settings answer (server: kindaframe/device_api.py) becomes rows of buttons;
each button carries the JSON patch it sends with POST /api/settings. Row 1 of each section is its
label (a disabled button). The current choice is marked with a check.

Pure: no KOReader imports (unit-tested in spec/content_spec.lua).
--]]

local M = {}

M.CHECK = "✓ "

local MODE_LABELS = { art = "Art", photo = "Photos", dashboard = "Dashboard", mixed = "Mixed" }
local GEN_LABELS = { chladni = "Chladni", flowfield = "Flow", attractor = "Attractor", orbits = "Orbits" }

local function mark(on, text) return (on and M.CHECK or "") .. text end

local function contains(list, v)
    for _i, x in ipairs(list or {}) do if x == v then return true end end
    return false
end

--- Generators after toggling `name`, or nil when that would leave none (the server needs at least one).
function M.toggle(list, name, all)
    local out = {}
    for _i, g in ipairs(all) do
        local on = contains(list, g)
        if g == name then on = not on end
        if on then out[#out + 1] = g end
    end
    if #out == 0 then return nil end
    return out
end

local function choice_row(label, options, current, patch_for)
    local row = { { text = label, enabled = false } }
    for _i, o in ipairs(options) do
        row[#row + 1] = { text = mark(o[1] == current, o[2]), patch = patch_for(o[1]) }
    end
    return row
end

--- Button rows for the page. Each button: { text=, enabled=false? , patch=table? }.
function M.rows(s)
    local rows = {}
    local modes = {}
    for _i, m in ipairs(s.modes or { "art", "photo", "dashboard", "mixed" }) do
        modes[#modes + 1] = { m, MODE_LABELS[m] or m }
    end
    rows[#rows + 1] = choice_row("Show", modes, s.mode, function(v) return { mode = v } end)

    local art = s.art or {}
    local gens = { { text = "Art", enabled = false } }
    for _i, g in ipairs(art.all or {}) do
        local on = contains(art.generators, g)
        local next_list = M.toggle(art.generators, g, art.all)
        gens[#gens + 1] = {
            text = mark(on, GEN_LABELS[g] or g),
            patch = next_list and { art = { generators = next_list } } or nil,
            enabled = next_list ~= nil, -- the last one left can't be switched off
        }
    end
    rows[#rows + 1] = gens
    rows[#rows + 1] = choice_row("Art order", { { "random", "Random" }, { "cycle", "In turn" } }, art.order,
        function(v) return { art = { order = v } } end)

    local photo = s.photo or {}
    rows[#rows + 1] = choice_row("Photos", { { "random", "Random" }, { "sequential", "In order" } }, photo.order,
        function(v) return { photo = { order = v } } end)
    rows[#rows + 1] = choice_row("Photo fit", { { "crop", "Fill screen" }, { "pad", "Whole photo" } }, photo.fit,
        function(v) return { photo = { fit = v } } end)

    local mixed = s.mixed or {}
    rows[#rows + 1] = choice_row("Mixed", { { "schedule", "By time of day" }, { "alternate", "Every sleep" } },
        mixed.strategy, function(v) return { mixed = { strategy = v } } end)
    return rows
end

--- Dialog title: where the answer came from, what's showing now, and the mixed schedule.
function M.title(s, route)
    local lines = { "Frame content" .. (route == "away" and " (away)" or "") }
    if s.mode == "mixed" then
        local now = MODE_LABELS[s.now] or s.now
        local mixed = s.mixed or {}
        if mixed.strategy == "alternate" then
            local names = {}
            for _i, m in ipairs(mixed.modes or {}) do names[#names + 1] = MODE_LABELS[m] or m end
            lines[#lines + 1] = "Mixed: " .. table.concat(names, " / ") .. ", one per sleep"
        else
            local parts = {}
            for _i, e in ipairs(mixed.schedule or {}) do
                parts[#parts + 1] = tostring(e[1]) .. " " .. (MODE_LABELS[e[2]] or tostring(e[2]))
            end
            lines[#lines + 1] = "Mixed: " .. table.concat(parts, ", ")
        end
        if now then lines[#lines + 1] = "Now: " .. now end
    end
    return table.concat(lines, "\n")
end

--- "scheme://host[:port]" of a URL, for building API URLs next to the frame URL.
function M.origin(url)
    return type(url) == "string" and url:match("^(https?://[^/%s]+)") or nil
end

--- Parse the child's reply "HTTP <code> @<route>\n<body>". @return code|nil, body_or_error, route
function M.parse_reply(text)
    if type(text) ~= "string" or text == "" then return nil, "no answer" end
    local head, body = text:match("^([^\n]*)\n?(.*)$")
    local code, route = head:match("^HTTP (%d+) ?@?(%a*)")
    if not code then
        local err = head:match("^ERR (.*)$") or head
        return nil, err, route
    end
    return tonumber(code), body, (route ~= "" and route or nil)
end

return M
