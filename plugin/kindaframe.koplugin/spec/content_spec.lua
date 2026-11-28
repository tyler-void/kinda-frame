local content = require("kf/content")

local S = {
    mode = "mixed", now = "dashboard", modes = { "art", "photo", "dashboard", "mixed" },
    art = { generators = { "chladni", "orbits" }, all = { "chladni", "flowfield", "attractor", "orbits" }, order = "random" },
    photo = { order = "random", fit = "crop" },
    mixed = { strategy = "schedule", modes = { "dashboard", "art" }, schedule = { { "06:00", "dashboard" }, { "21:00", "art" } } },
}

local function find(rows, text)
    for _r, row in ipairs(rows) do
        for _b, b in ipairs(row) do if b.text == text then return b end end
    end
end

describe("content.rows", function()
    it("marks the current choices and carries the patch to send", function()
        local rows = content.rows(S)
        assert_eq(rows[1][1].text, "Show"); assert_false(rows[1][1].enabled)
        assert_true(find(rows, "✓ Mixed") ~= nil)
        assert_eq(rows[2][1].text, "Art"); assert_nil(rows[2][1].patch, "section label")
        assert_eq(find(rows, "Dashboard").patch.mode, "dashboard")
        assert_eq(find(rows, "Whole photo").patch.photo.fit, "pad")
        assert_eq(find(rows, "Every sleep").patch.mixed.strategy, "alternate")
    end)
    it("toggles generators, keeping the server's order", function()
        local rows = content.rows(S)
        local flow = find(rows, "Flow").patch.art.generators
        assert_eq(table.concat(flow, ","), "chladni,flowfield,orbits")
        local off = find(rows, "✓ Orbits").patch.art.generators
        assert_eq(table.concat(off, ","), "chladni")
    end)
    it("the last generator can't be switched off", function()
        local s = { art = { generators = { "orbits" }, all = S.art.all } }
        local b = find(content.rows(s), "✓ Orbits")
        assert_false(b.enabled); assert_nil(b.patch)
    end)
end)

describe("content.title", function()
    it("explains a mixed schedule and what shows now", function()
        assert_eq(content.title(S, "away"), "Frame content (away)\nMixed: 06:00 Dashboard, 21:00 Art\nNow: Dashboard")
        assert_eq(content.title({ mode = "art" }, "home"), "Frame content")
        local alt = { mode = "mixed", mixed = { strategy = "alternate", modes = { "art", "photo" } } }
        assert_eq(content.title(alt), "Frame content\nMixed: Art / Photos, one per sleep")
    end)
end)

describe("content helpers", function()
    it("origin and reply parsing", function()
        assert_eq(content.origin("http://192.168.1.5:8787/frame.png"), "http://192.168.1.5:8787")
        assert_eq(content.origin("https://frame.example.com/frame.png?x=1"), "https://frame.example.com")
        assert_nil(content.origin(nil))
        local code, body, route = content.parse_reply('HTTP 200 @away\n{"mode":"art"}')
        assert_eq(code, 200); assert_eq(body, '{"mode":"art"}'); assert_eq(route, "away")
        local c2, err = content.parse_reply("ERR timeout @home")
        assert_nil(c2); assert_eq(err, "timeout @home")
        assert_nil((content.parse_reply("")))
    end)
end)
