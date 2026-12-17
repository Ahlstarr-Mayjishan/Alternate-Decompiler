-- Lune tests for the pure logic of `dev/scripts/Potassium Live.luau` (JSON hardening, player-name masking, value
-- sanitizing, argument type evidence, record bookkeeping, timing buckets, the namecall hook's pass-through contract).
-- No Roblox, no Potassium: the real code is cut out of the agent by anchors, loaded with `@lune/luau`, and run against
-- small fakes (instances, players, clock, file functions).
--
-- Run from the repository root (Lune 0.10+):   lune run dev/tests/live_lune.luau
-- Another copy of the agent:                   lune run dev/tests/live_lune.luau "Roblox scripts/Potassium Live.luau"
--
-- Blocks that exist only on some branches are tested when present and reported as SKIP otherwise:
--   sticky player masks + UserId masking (`playerIds`), value samples (`SAMPLES-BEGIN`), the permanent namecall hook
--   (`OUTGOING.ensureHook`) and the find probe (`FIND-BEGIN`).
-- Not testable here: anything that needs the real game (hookmetamethod on the live client, getconnections, signals,
-- decompile/getscriptbytecode, the file mailbox loop, WebSocket). Those stay covered by playing a real game.

local fs = require("@lune/fs")
local luau = require("@lune/luau")
local process = require("@lune/process")
local serde = require("@lune/serde")

-- ===== Load the agent's pure blocks ================================================================================

local function findLive()
	for _, arg in ipairs(process.args) do
		if arg ~= "--" then
			return arg
		end
	end
	for _, candidate in
		{ "dev/scripts/Potassium Live.luau", "scripts/Potassium Live.luau", "../scripts/Potassium Live.luau" }
	do
		if fs.isFile(candidate) then
			return candidate
		end
	end
	error("Potassium Live.luau not found; run from the repository root or pass its path")
end

local LIVE_PATH = findLive()
local LIVE = fs.readFile(LIVE_PATH)

-- Returns the text from `startAnchor` (included) up to `endAnchor` (excluded); errors name the anchor that moved.
local function slice(label, startAnchor, endAnchor, optional)
	local s = string.find(LIVE, startAnchor, 1, true)
	if not s then
		if optional then
			return nil
		end
		error(label .. ": start anchor not found: " .. startAnchor)
	end
	local e = string.find(LIVE, endAnchor, s + #startAnchor, true)
	if not e then
		error(label .. ": end anchor not found: " .. endAnchor)
	end
	return string.sub(LIVE, s, e - 1)
end

local BLOCKS = {
	slice("json", "-- JSON hardening", "\nlocal state = {"),
	slice("core", "local CORE_ROOTS = {", "local function enqueue("),
	slice("probes", "\nlocal PROBES = {}", "-- Persisted live evidence"),
	slice("evidence", "-- EVIDENCE-BEGIN", "-- EVIDENCE-END"),
	slice("records", "local function recordCall(", "local function sortedChildren("),
	slice("outgoing", "-- OUTGOING-HOOK-BEGIN", "-- OUTGOING-HOOK-END"),
}
local findBlock = slice("find", "-- FIND-BEGIN", "-- FIND-END", true)
if findBlock then
	table.insert(BLOCKS, findBlock)
end

-- Names that do not exist on this branch read as globals and come back nil, which is how optional parts are detected.
local EXPORTS = {
	"validUtf8",
	"safeJsonString",
	"safeJsonNumber",
	"try",
	"isCore",
	"PROBES",
	"playerNames",
	"playerIds",
	"refreshPlayerNames",
	"maskName",
	"maskText",
	"maskedPath",
	"newBudget",
	"over",
	"clampInt",
	"round2",
	"resolvePath",
	"countKeys",
	"sanitizeValue",
	"shapeOf",
	"sampleOf",
	"SAMPLES",
	"EVIDENCE",
	"recordCall",
	"newRecord",
	"OUTGOING",
	"FIND",
}
local exportLines = {}
for _, name in ipairs(EXPORTS) do
	table.insert(exportLines, string.format("\t%s = %s,", name, name))
end
local CHUNK = table.concat(BLOCKS, "\n") .. "\nreturn {\n" .. table.concat(exportLines, "\n") .. "\n}\n"

-- ===== Fakes =======================================================================================================

local function typed(typeName, fields, text)
	return setmetatable(fields or {}, {
		__typeName = typeName,
		__tostring = function()
			return text or typeName
		end,
	})
end

local function fakeTypeof(value)
	if type(value) == "table" then
		local mt = getmetatable(value)
		if type(mt) == "table" and rawget(mt, "__typeName") then
			return rawget(mt, "__typeName")
		end
	end
	return typeof(value)
end

local InstanceMethods = {}
local InstanceMT = { __typeName = "Instance" }
InstanceMT.__index = InstanceMethods
InstanceMT.__tostring = function(self)
	return rawget(self, "Name")
end

function InstanceMethods.GetChildren(self)
	return table.clone(rawget(self, "_children"))
end
function InstanceMethods.FindFirstChild(self, name)
	for _, child in ipairs(rawget(self, "_children")) do
		if child.Name == name then
			return child
		end
	end
	return nil
end
function InstanceMethods.IsA(self, className)
	return self.ClassName == className or (rawget(self, "_isA") or {})[className] == true
end
function InstanceMethods.IsDescendantOf(self, ancestor)
	local current = self.Parent
	while current do
		if current == ancestor then
			return true
		end
		current = current.Parent
	end
	return false
end
function InstanceMethods.GetAttribute(self, name)
	return (rawget(self, "_attributes") or {})[name]
end
function InstanceMethods.HasTag(self, tag)
	return (rawget(self, "_tags") or {})[tag] == true
end

local function newInstance(name, className, parent, extra)
	local self = setmetatable({ Name = name, ClassName = className, Parent = parent, _children = {} }, InstanceMT)
	for k, v in pairs(extra or {}) do
		rawset(self, k, v)
	end
	if parent then
		table.insert(rawget(parent, "_children"), self)
	end
	return self
end

-- A fresh agent with its own state for every test.
local function fresh(opts)
	opts = opts or {}
	local world = { now = 0, waits = 0, files = {}, players = opts.players or {}, genv = {} }
	local game = newInstance("Game", "DataModel", nil)
	local Players = newInstance("Players", "Players", game)
	world.game, world.Players = game, Players
	rawset(Players, "GetPlayers", function()
		return world.players
	end)
	rawset(Players, "LocalPlayer", opts.localPlayer)
	newInstance("Workspace", "Workspace", game)
	newInstance("ReplicatedStorage", "ReplicatedStorage", game)
	newInstance("CoreGui", "CoreGui", game)
	local tagged = {}
	world.tagged = tagged
	rawset(game, "GetService", function(_, name)
		if name == "CollectionService" then
			return {
				GetTagged = function(_, tag)
					return tagged[tag] or {}
				end,
			}
		end
		return InstanceMethods.FindFirstChild(game, name)
	end)

	local env = {
		game = game,
		Players = Players,
		typeof = fakeTypeof,
		PROBE_DIR = "AHL Live/test/probe",
		PROBE_SLICE = 0.01,
		root = "AHL Live/test",
		session = "session-test",
		CORE_ROOTS = nil,
		probeCapabilities = { hookmetamethod = opts.hookmetamethod ~= nil },
		env = world.genv,
		os = setmetatable({
			clock = function()
				return world.now
			end,
			time = function()
				return 1700000000
			end,
		}, { __index = os }),
		task = setmetatable({
			wait = function()
				world.waits += 1
				world.now += opts.waitAdvances or 0
			end,
		}, { __index = task }),
		HttpService = {
			JSONEncode = function(_, value)
				return serde.encode("json", value)
			end,
		},
		isfolder = function()
			return true
		end,
		makefolder = function() end,
		isfile = function(path)
			return world.files[path] ~= nil
		end,
		readfile = function(path)
			return world.files[path] or error("no file " .. path)
		end,
		writefile = function(path, text)
			world.files[path] = text
		end,
		appendfile = function(path, text)
			if opts.appendFails then
				error("disk full")
			end
			world.files[path] = (world.files[path] or "") .. text
		end,
		getnamecallmethod = function()
			return world.method
		end,
		checkcaller = function()
			return world.ours == true
		end,
		newcclosure = function(fn)
			return fn
		end,
		hookmetamethod = opts.hookmetamethod,
	}
	if opts.noAppendfile then
		env.appendfile = nil
		env.appendfile = false -- `type(appendfile) == "function"` must be false; nil would fall back to a global
	end
	local fn = luau.load(CHUNK, { debugName = "Potassium Live (pure blocks)", environment = env })
	local api = fn()
	return api, world
end

local function player(name, displayName, userId)
	return { Name = name, DisplayName = displayName, UserId = userId }
end

-- ===== Tiny test runner ============================================================================================

local counts = { pass = 0, fail = 0, skip = 0, known = 0 }

local function show(value)
	local ok, text = pcall(serde.encode, "json", value)
	return ok and text or tostring(value)
end

local function deepEqual(a, b)
	if type(a) ~= type(b) then
		return false
	end
	if type(a) ~= "table" or a == b or getmetatable(a) ~= nil or getmetatable(b) ~= nil then
		return a == b or (a ~= a and b ~= b) -- fakes (instances, Roblox types) compare by identity
	end
	for k, v in pairs(a) do
		if not deepEqual(v, b[k]) then
			return false
		end
	end
	for k in pairs(b) do
		if a[k] == nil then
			return false
		end
	end
	return true
end

local function eq(actual, expected, what)
	if not deepEqual(actual, expected) then
		error(string.format("%s\n      expected: %s\n      actual:   %s", what or "value", show(expected), show(actual)), 2)
	end
end

local function check(condition, what)
	if not condition then
		error(what or "check failed", 2)
	end
end

local function test(name, fn)
	local ok, err = xpcall(fn, function(e)
		return tostring(e) .. "\n" .. debug.traceback(nil, 2)
	end)
	if ok then
		counts.pass += 1
		print("ok    " .. name)
	elseif type(err) == "string" and string.find(err, "^__SKIP__") then
		counts.skip += 1
		print("SKIP  " .. name .. " (" .. string.match(err, "^__SKIP__([^\n]*)") .. ")")
	else
		counts.fail += 1
		print("FAIL  " .. name .. "\n      " .. string.gsub(tostring(err), "\n", "\n      "))
	end
end

local function skip(why)
	error("__SKIP__" .. why, 0)
end

-- A test for a bug that is reported but not fixed yet: a failure is listed as KNOWN and does not fail the run; a pass
-- says the marker can become a plain `test`.
local function known(name, fn)
	local ok, err = pcall(fn)
	if ok then
		counts.pass += 1
		print("ok    " .. name .. " (KNOWN bug no longer reproduces: turn this into a plain test)")
	else
		counts.known += 1
		print("KNOWN " .. name .. "\n      " .. string.gsub(tostring(err), "\n", "\n      "))
	end
end

local function decode(line)
	return serde.decode("json", line)
end

print("Potassium Live pure-logic tests: " .. LIVE_PATH)

-- ===== JSON hardening ==============================================================================================

test("safeJsonString keeps short text and turns nil/numbers into text", function()
	local api = fresh()
	eq(api.safeJsonString("abc", 10), "abc")
	eq(api.safeJsonString(nil), "")
	eq(api.safeJsonString(12), "12")
end)

test("safeJsonString cuts long text to maxBytes with ... and never splits a UTF-8 character", function()
	local api = fresh()
	local cut = api.safeJsonString(string.rep("x", 50), 10)
	eq(cut, "xxxxxxx...")
	eq(#cut, 10, "length")
	local accents = api.safeJsonString(string.rep("é", 5), 8) -- 10 bytes; the 5th byte starts a character
	eq(accents, "éé...")
	check(api.validUtf8(accents), "result must be valid UTF-8")
end)

test("safeJsonString replaces invalid UTF-8 but keeps newlines and tabs", function()
	local api = fresh()
	eq(api.safeJsonString("a\255b\n\tc"), "a?b\n\tc")
	check(not api.validUtf8("a\255"), "validUtf8 rejects a lone 0xFF")
end)

test("safeJsonNumber turns NaN, infinities and non-numbers into 0", function()
	local api = fresh()
	eq(api.safeJsonNumber(0 / 0), 0)
	eq(api.safeJsonNumber(math.huge), 0)
	eq(api.safeJsonNumber(-math.huge), 0)
	eq(api.safeJsonNumber("5"), 0)
	eq(api.safeJsonNumber(1.5), 1.5)
end)

test("try returns the first result or nil on error", function()
	local api = fresh()
	eq(
		api.try(function(a)
			return a * 2, "ignored"
		end, 21),
		42
	)
	eq(api.try(error, "boom"), nil)
end)

test("isCore: CoreGui and its descendants are core, Workspace is not", function()
	local api, world = fresh()
	local core = world.game:FindFirstChild("CoreGui")
	local deep = newInstance("Inner", "Frame", newInstance("Gui", "ScreenGui", core))
	check(api.isCore(core) and api.isCore(deep), "CoreGui subtree")
	check(not api.isCore(newInstance("Part", "Part", world.game:FindFirstChild("Workspace"))), "Workspace part")
end)

-- ===== Player-name masking =========================================================================================

test("refreshPlayerNames keeps names and display names of 3+ chars, survives a broken player", function()
	local broken = setmetatable({}, {
		__index = function()
			error("property locked")
		end,
	})
	local api = fresh({ players = { player("Bob", "Bo", 111), player("", "Zed", 222), broken } })
	api.refreshPlayerNames()
	check(api.playerNames["Bob"], "Name kept")
	check(api.playerNames["Zed"], "DisplayName of 3 chars kept")
	check(not api.playerNames["Bo"], "DisplayName under 3 chars ignored")
	check(not api.playerNames[""], "empty Name ignored")
end)

test("maskName replaces only an exact player name", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	eq(api.maskName("Bob"), "<Account>")
	eq(api.maskName("Builder"), "<Account>")
	eq(api.maskName("Bobby"), "Bobby")
end)

test("maskText replaces every occurrence and escapes pattern characters in names", function()
	local api = fresh({ players = { player("Bob", "B.b", 1) } })
	api.refreshPlayerNames()
	eq(api.maskText("Bob hit Bob"), "<Account> hit <Account>")
	eq(api.maskText("Bxb"), "Bxb", "a '.' in a display name is not a wildcard")
	eq(api.maskText("B.b wins"), "<Account> wins")
end)

test("maskText leaves names under 3 chars in free text (maskName still masks the exact name)", function()
	local api = fresh({ players = { player("Al", "Al", 1) } })
	api.refreshPlayerNames()
	eq(api.maskText("Always Al"), "Always Al")
	eq(api.maskName("Al"), "<Account>")
end)

test("maskedPath masks player segments, marks parentless roots as Nil, caps segment length", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local character = newInstance("Bob", "Model", world.game:FindFirstChild("Workspace"))
	local tool = newInstance("Sword", "Tool", character)
	eq(api.maskedPath(tool), "Workspace/<Account>/Sword")
	local orphan = newInstance("Loose", "Folder", nil)
	eq(api.maskedPath(newInstance("Kid", "Part", orphan)), "Nil/Loose/Kid")
	local long = newInstance(string.rep("n", 200), "Folder", world.game:FindFirstChild("Workspace"))
	eq(#api.maskedPath(long), #"Workspace/" + 120)
end)

test("maskedPath stops after 64 levels", function()
	local api, world = fresh()
	local current = world.game:FindFirstChild("Workspace")
	for i = 1, 70 do
		current = newInstance("L" .. i, "Folder", current)
	end
	local path = api.maskedPath(current)
	local segments = string.split(path, "/")
	eq(#segments, 65, "64 levels plus the Nil marker")
	eq(segments[1], "Nil")
	eq(segments[65], "L70")
end)

test("a player who left the server is still masked", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 123456789) } })
	if api.playerIds == nil then
		skip("this branch forgets players who leave; PR #6 keeps them for the session")
	end
	api.refreshPlayerNames()
	world.players = {}
	api.refreshPlayerNames()
	eq(api.maskName("Bob"), "<Account>")
	eq(api.maskText("Plot_Bob"), "Plot_<Account>")
end)

test("UserIds of players are masked as segments and as whole digit runs", function()
	local api = fresh({ players = { player("Bob", "Builder", 123456789), player("Amy", "Amy", 42) } })
	if api.playerIds == nil then
		skip("no UserId masking on this branch; PR #6 adds it")
	end
	api.refreshPlayerNames()
	eq(api.maskName("123456789"), "<Account>")
	eq(api.maskText("Plot_123456789"), "Plot_<Account>")
	eq(api.maskText("1234567890"), "1234567890", "a longer number that only contains the id stays")
	eq(api.maskName("42"), "<Account>", "short ids still mask an exact segment")
	eq(api.maskText("x42y"), "x42y", "short ids are not searched inside text")
end)

test("maskText is idempotent and never rewrites its own placeholder", function()
	local api = fresh({ players = { player("Acc", "Acc", 7) } })
	if api.playerIds == nil then
		skip("on this branch a name inside '<Account>' rewrites the placeholder; PR #6 fixes it")
	end
	api.refreshPlayerNames()
	local once = api.maskText("Acc saw <Account>")
	eq(once, "<Account> saw <Account>")
	eq(api.maskText(once), once)
end)

local function containedNames()
	-- With players "Bob" and "Bobby", masking "Bob" first turns "Bobby" into "<Account>by", which still shows the longer
	-- name. Longer names have to be replaced first. Several pairs, because the order of `pairs` decides which one wins.
	local api = fresh({
		players = {
			player("Bob", "Bobby", 1),
			player("Max", "Maxwell", 2),
			player("Ann", "Annabel", 3),
			player("Kai", "Kaito", 4),
		},
	})
	api.refreshPlayerNames()
	eq(api.maskText("Bobby Maxwell Annabel Kaito"), "<Account> <Account> <Account> <Account>")
end

-- Master masks names in `pairs` order (a KNOWN bug there); PR #6 masks longer names first, so with its code this is a
-- normal test that must pass.
if fresh().playerIds ~= nil then
	test("a name that contains another player's name is masked whole", containedNames)
else
	known("a name that contains another player's name is masked whole (fixed in PR #6)", containedNames)
end

test("maskedPath also masks names embedded in a segment", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 1) } })
	if api.playerIds == nil then
		skip("on this branch only whole segments are masked; PR #6 masks embedded names")
	end
	api.refreshPlayerNames()
	local plot = newInstance("Plot_Bob", "Folder", world.game:FindFirstChild("Workspace"))
	eq(api.maskedPath(plot), "Workspace/Plot_<Account>")
end)

-- ===== Budget ======================================================================================================

test("over: no budget never stops; a budget yields every slice and stops after its compute limit", function()
	local api, world = fresh()
	check(api.over(nil) == false, "nil budget")
	local b = api.newBudget(0.05)
	world.now = 0.005
	check(api.over(b) == false and world.waits == 0, "inside the first slice: no yield")
	world.now = 0.011
	check(api.over(b) == false and world.waits == 1, "slice used up: one yield")
	for _ = 1, 4 do
		world.now += 0.011
		api.over(b)
	end
	check(world.now - b.started > b.limit, "spent more than the limit")
	check(api.over(b) == true and b.spent, "stops once the work passed the limit")
	world.now += 10
	check(api.over(b) == true, "stays stopped")
end)

test("over: wall time above 4x the limit stops even with little compute", function()
	local api, world = fresh({ waitAdvances = 1 }) -- every yield costs a full second of wall time
	local b = api.newBudget(0.05)
	world.now = 0.011
	check(api.over(b) == false, "first slice")
	world.now += 0.011
	check(api.over(b) == true, "about 1 s of wall time is more than 4 x 0.05 s")
end)

-- ===== Probe argument helpers ======================================================================================

test("clampInt floors and clamps, returns the default for non-numbers and NaN", function()
	local api = fresh()
	eq(api.clampInt(3.7, 1, 10, 5), 3)
	eq(api.clampInt(-4, 1, 10, 5), 1)
	eq(api.clampInt(99, 1, 10, 5), 10)
	eq(api.clampInt("7", 1, 10, 5), 5)
	eq(api.clampInt(0 / 0, 1, 10, 5), 5)
	eq(api.clampInt(nil, 1, 10, 5), 5)
end)

test("round2 rounds to 2 decimals and treats NaN as 0", function()
	local api = fresh()
	eq(api.round2(1.236), 1.24)
	eq(api.round2(2.5), 2.5)
	eq(api.round2(0 / 0), 0)
end)

test("countKeys stops at the cap", function()
	local api = fresh()
	local t = {}
	for i = 1, 50 do
		t["k" .. i] = i
	end
	eq(api.countKeys(t, 10), 10)
	eq(api.countKeys({ a = 1, b = 2 }, 10), 2)
end)

test("resolvePath walks slash and dot paths and drops a leading 'game'", function()
	local api, world = fresh()
	local remotes = newInstance("Remotes", "Folder", world.game:FindFirstChild("ReplicatedStorage"))
	local action = newInstance("Action", "RemoteEvent", remotes)
	eq(api.resolvePath("ReplicatedStorage/Remotes/Action"), action)
	eq(api.resolvePath("game.ReplicatedStorage.Remotes.Action"), action)
	eq(api.resolvePath("ReplicatedStorage\\Remotes"), remotes)
end)

test("resolvePath rejects bad input and masks names in its error", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local none, err = api.resolvePath("")
	check(none == nil and err == "invalid path", "empty")
	none, err = api.resolvePath(string.rep("a", 501))
	check(none == nil and err == "invalid path", "too long")
	none, err = api.resolvePath(42)
	check(none == nil and err == "invalid path", "not a string")
	none, err = api.resolvePath("Workspace/Bob")
	eq(err, "not found at segment 2 (<Account>)")
end)

test("resolvePath maps <LocalPlayer> and masked or real player names under Players to the local player", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local none, err = api.resolvePath("<LocalPlayer>/Backpack")
	check(none == nil and err == "LocalPlayer not available", "no local player")
	local api2, world2 = fresh({ players = { player("Bob", "Builder", 1) } })
	local me = newInstance("Bob", "Player", world2.Players)
	rawset(world2.Players, "LocalPlayer", me)
	local backpack = newInstance("Backpack", "Backpack", me)
	api2.refreshPlayerNames()
	eq(api2.resolvePath("<LocalPlayer>/Backpack"), backpack)
	eq(api2.resolvePath("Players/<Account>/Backpack"), backpack)
	eq(api2.resolvePath("Players/Bob/Backpack"), backpack)
	eq(world.Players.LocalPlayer, nil)
end)

-- ===== Value sanitizing ============================================================================================

test("sanitizeValue: scalars, functions, instances and Roblox value types", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local part = newInstance("Part", "Part", world.game:FindFirstChild("Workspace"))
	local s = function(v)
		return api.sanitizeValue(v, 0, 2, 10, 20, {}, nil)
	end
	eq(s("hello Bob"), "hello <Account>")
	eq(s(string.rep("y", 40)), string.rep("y", 17) .. "...")
	eq(s(0 / 0), 0)
	eq(s(true), true)
	eq(s(nil), nil)
	eq(s(print), "<function>")
	eq(s(part), "Workspace/Part")
	eq(s(typed("Vector3", {}, "1, 2, 3")), "1, 2, 3")
	eq(s(typed("EnumItem", {}, "Enum.KeyCode.E")), "Enum.KeyCode.E")
	eq(s(typed("CFrame")), "<CFrame>", "other Roblox types only show their type")
	eq(s(coroutine.create(print)), "<thread>")
end)

test("sanitizeValue: arrays keep order, cap length and mask strings", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	eq(api.sanitizeValue({ 1, "Bob", true }, 0, 2, 10, 50, {}, nil), { 1, "<Account>", true })
	local long = {}
	for i = 1, 15 do
		long[i] = i
	end
	local out = api.sanitizeValue(long, 0, 2, 10, 50, {}, nil)
	eq(#out, 11)
	eq(out[10], 10)
	eq(out[11], "<+5 more>")
end)

test("sanitizeValue: maps sort and mask their keys, cap keys, show cycles and depth limits", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local out = api.sanitizeValue({ zeta = 1, Bob_score = 2, [5] = "five" }, 0, 2, 10, 50, {}, nil)
	eq(out, { zeta = 1, ["<Account>_score"] = 2, ["[5]"] = "five" })
	local many = {}
	for i = 1, 14 do
		many["k" .. string.format("%02d", i)] = i
	end
	local capped = api.sanitizeValue(many, 0, 2, 10, 50, {}, nil)
	eq(capped["<more>"], 4)
	local cyclic = { name = "loop" }
	cyclic.self = cyclic
	eq(api.sanitizeValue(cyclic, 0, 3, 10, 50, {}, nil), { name = "loop", self = "<cycle>" })
	eq(api.sanitizeValue({ inner = { a = 1, b = 2 } }, 0, 1, 10, 50, {}, nil), { inner = "table{2 keys}" })
end)

test("shapeOf lists argument types (tables as key counts) for at most 12 arguments", function()
	local api = fresh()
	eq(api.shapeOf(table.pack("a", 1, nil, { x = 1, y = 2 }, typed("Vector3"))), {
		"string",
		"number",
		"nil",
		"table{2 keys}",
		"Vector3",
	})
	local packed = table.pack(table.unpack(table.create(20, true)))
	eq(#api.shapeOf(packed), 12)
end)

test("sampleOf keeps at most 8 masked, shallow argument values", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	eq(api.sampleOf(table.pack("Bob", nil, { a = { b = 1 } })), { "<Account>", "<nil>", { a = "table{1 keys}" } })
	eq(#api.sampleOf(table.pack(table.unpack(table.create(20, 1)))), 8)
end)

-- ===== Type evidence (EVIDENCE block) ==============================================================================

test("EVIDENCE.typeTag names primitives, Roblox types and instance classes safely", function()
	local api, world = fresh()
	local E = api.EVIDENCE
	eq(E.typeTag("x"), "string")
	eq(E.typeTag(nil), "nil")
	eq(E.typeTag(typed("Vector3")), "Vector3")
	eq(E.typeTag(newInstance("P", "Part", world.game)), "Instance:Part")
	eq(E.typeTag(newInstance("W", "Weird Class!", world.game)), "Instance:Weird_Class_")
	local locked = setmetatable({}, InstanceMT) -- reading ClassName fails like a locked instance
	rawset(locked, "_children", {})
	setmetatable(locked, {
		__typeName = "Instance",
		__index = function()
			error("locked")
		end,
	})
	eq(E.typeTag(locked), "Instance:Instance")
end)

test("EVIDENCE.note counts calls, keeps distinct arities and unions slot types", function()
	local api = fresh()
	local E = api.EVIDENCE
	local ev = E.new()
	E.note(ev, table.pack("a", 1))
	E.note(ev, table.pack(true))
	E.note(ev, table.pack("b", 2))
	eq(ev.count, 3)
	eq(ev.arities, { 2, 1 })
	eq(E.types(ev), { "boolean|string", "number" })
end)

test("EVIDENCE.note caps slots at 12, tags at 6 per slot (then 'other') and arities at 8", function()
	local api = fresh()
	local E = api.EVIDENCE
	local ev = E.new()
	for n = 1, 20 do
		E.note(ev, table.pack(table.unpack(table.create(n, 0))))
	end
	eq(#ev.arities, 8)
	eq(#E.types(ev), 12)
	local slot = E.new()
	for _, v in ipairs({ "s", 1, true, {}, print, typed("Vector3"), typed("Color3"), typed("UDim2") }) do
		E.note(slot, table.pack(v))
	end
	eq(slot.slots[1].n, 6)
	check(slot.slots[1].tags.other, "7th distinct type becomes 'other'")
	check(not slot.slots[1].tags.UDim2, "8th type is not kept")
end)

test("EVIDENCE.types marks missing slots as nil", function()
	local api = fresh()
	local E = api.EVIDENCE
	local ev = E.new()
	ev.slots[3] = { tags = { number = true }, n = 1 }
	eq(E.types(ev), { "nil", "nil", "number" })
end)

test("EVIDENCE.line writes types only, a masked path and sorted arities", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local E = api.EVIDENCE
	local ev = E.new()
	E.note(ev, table.pack("secret value", 99))
	E.note(ev, table.pack("x"))
	local line = E.line("Workspace/Bob/Remote", "RemoteEvent", "S->C", ev)
	local data = decode(line)
	eq(data.kind, "argShape")
	eq(data.path, "Workspace/<Account>/Remote")
	eq(data.arities, { 1, 2 })
	eq(ev.arities, { 2, 1 }, "the record's own arities are not reordered")
	eq(data.types, { "string", "number" })
	eq(data.session, "session-test")
	check(not string.find(line, "secret value", 1, true), "values never leave the agent")
	check(not string.find(line, "99", 1, true), "numbers never leave the agent")
end)

test("EVIDENCE.listenerLine and timingLine carry metadata only", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local E = api.EVIDENCE
	local listener = decode(E.listenerLine("RS/Bob", "RemoteEvent", "no-listener", 0 / 0))
	eq(listener, {
		kind = "listener",
		path = "RS/<Account>",
		className = "RemoteEvent",
		direction = "S->C",
		state = "no-listener",
		checks = 0,
		at = 1700000000,
		session = "session-test",
	})
	local t = api.OUTGOING.newTiming()
	t.sends, t.minGap, t.maxPerSec = 3, 0.12345, 2
	local fire = decode(E.timingLine("RS/Fire", "RemoteEvent", t))
	eq(fire.minGapMs, 0.123)
	eq(fire.sends, 3)
	check(fire.rtt == nil and fire.starts == nil, "FireServer lines carry no round trips")
	t.starts, t.done = 2, 1
	local invoke = decode(E.timingLine("RS/Ask", "RemoteFunction", t))
	eq(invoke.starts, 2)
	eq(invoke.done, 1)
	eq(#invoke.rtt, 16)
end)

test("EVIDENCE.append writes whole lines under the cap and counts bytes", function()
	local api, world = fresh()
	local E = api.EVIDENCE
	E.capBytes = 20
	eq(E.append({ "aaaa", "bbbb", "cccccccccccc", "dd" }), 2, "stops at the first line that does not fit")
	eq(world.files[E.file], "aaaa\nbbbb\n")
	eq(E.bytes, 10)
	eq(E.append({ "eeeeeeeeeeeeeeeeeeee" }), 0, "nothing fits")
	eq(E.append({}), 0)
end)

test("EVIDENCE.append returns 0 and keeps its byte count when the write fails", function()
	local api = fresh({ appendFails = true })
	eq(api.EVIDENCE.append({ "x" }), 0)
	eq(api.EVIDENCE.bytes, 0)
end)

test("EVIDENCE.append falls back to readfile + writefile without appendfile", function()
	local api, world = fresh({ noAppendfile = true })
	local E = api.EVIDENCE
	world.files[E.file] = "old\n"
	eq(E.append({ "new" }), 1)
	eq(world.files[E.file], "old\nnew\n")
end)

test("EVIDENCE.flush: remote events both ways, functions only C->S, bindables never, plus timing and listener lines", function()
	local api, world = fresh()
	local E = api.EVIDENCE
	local function rec(path, className, inCount, outCount)
		local r = { path = path, className = className, ev = E.new() }
		for _ = 1, inCount do
			E.note(r.ev, table.pack(1))
		end
		if outCount then
			r.outgoing = { ev = E.new(), timing = api.OUTGOING.newTiming() }
			for _ = 1, outCount do
				E.note(r.outgoing.ev, table.pack("x"))
			end
			r.outgoing.timing.sends = outCount
		end
		return r
	end
	local records = {
		rec("RS/Event", "RemoteEvent", 2, 1),
		rec("RS/Func", "RemoteFunction", 3, 1),
		rec("RS/Bind", "BindableEvent", 4, 1),
		rec(nil, "RemoteEvent", 1),
		rec("RS/Quiet", "UnreliableRemoteEvent", 0),
	}
	records[5].listener = "no-listener"
	records[2].listener = "connected" -- RemoteFunctions never report listener state
	local written = E.flush(records)
	local lines = {}
	for line in string.gmatch(world.files[E.file], "[^\n]+") do
		local d = decode(line)
		table.insert(lines, d.kind .. " " .. d.direction .. " " .. d.path)
	end
	eq(lines, {
		"argShape S->C RS/Event",
		"argShape C->S RS/Event",
		"argShape C->S RS/Func",
		"timing C->S RS/Event",
		"timing C->S RS/Func",
		"timing C->S RS/Bind",
		"listener S->C RS/Quiet",
	})
	eq(written, 7)
end)

-- ===== Watch records ===============================================================================================

test("recordCall keeps the first shape, up to 5 arities and 3 masked samples", function()
	local api = fresh({ players = { player("Bob", "Builder", 1) } })
	api.refreshPlayerNames()
	local r = api.newRecord()
	api.recordCall(r, table.pack("Bob", 1))
	for n = 1, 8 do
		api.recordCall(r, table.pack(table.unpack(table.create(n, true))))
	end
	eq(r.count, 9)
	eq(r.shape, { "string", "number" })
	eq(r.arities, { 2, 1, 3, 4, 5 })
	eq(#r.samples, 3)
	eq(r.samples[1], { "<Account>", 1 })
	eq(r.ev.count, 9)
end)

-- ===== Outgoing hook (pass-through contract, with a fake original) =================================================

test("OUTGOING.bucket uses the 15 edges plus an open last bucket", function()
	local api = fresh()
	local O = api.OUTGOING
	eq(#O.gapEdgesMs, 15)
	eq(O.bucket(0), 1)
	eq(O.bucket(1), 1)
	eq(O.bucket(1.0001), 2)
	eq(O.bucket(3000), 15)
	eq(O.bucket(3000.1), 16)
end)

test("makeHook passes arguments and results through unchanged and records types only", function()
	local api, world = fresh()
	local O = api.OUTGOING
	local remote, other = {}, {}
	local rec = O.newRecord()
	local seen
	local ctx = { active = true, byRemote = { [remote] = rec } }
	ctx.original = function(self, ...)
		seen = table.pack(self, ...)
		return "r", nil, "z", nil
	end
	local hook = O.makeHook(ctx)
	world.method = "FireServer"
	local results = table.pack(hook(remote, "a", nil, 3))
	eq(results.n, 4, "trailing nil results survive")
	eq(results[1], "r")
	eq(results[3], "z")
	eq(seen.n, 4)
	check(seen[1] == remote and seen[2] == "a" and seen[3] == nil and seen[4] == 3, "arguments unchanged")
	eq(rec.count, 1)
	eq(api.EVIDENCE.types(rec.ev), { "string", "nil", "number" })
	hook(other, 1) -- not watched
	world.method = "GetChildren"
	hook(remote) -- not a send
	world.method, world.ours = "FireServer", true
	hook(remote) -- our own call
	world.ours = false
	eq(rec.count, 1, "only watched sends from game code count")
	ctx.active = false
	hook(remote)
	eq(rec.count, 1, "an inactive hook only forwards")
end)

test("makeHook times InvokeServer round trips and lets the original's error through", function()
	local api, world = fresh()
	local O = api.OUTGOING
	local remote = {}
	local rec = O.newRecord()
	local ctx = { active = true, byRemote = { [remote] = rec } }
	local hook = O.makeHook(ctx)
	world.method = "InvokeServer"
	ctx.original = function()
		world.now += 0.3
		return "answer"
	end
	world.now = 5
	eq(hook(remote), "answer")
	eq(rec.timing.starts, 1)
	eq(rec.timing.done, 1)
	eq(rec.timing.rtt[12], 1, "300 ms falls in the 400 ms bucket")
	ctx.original = function()
		error("server said no", 0)
	end
	local ok, err = pcall(hook, remote)
	check(not ok and err == "server said no", "error passes through unchanged")
	eq(rec.timing.starts, 2)
	eq(rec.timing.done, 1, "a failed invoke stays incomplete")
end)

test("OUTGOING.timeSend tracks the smallest gap and the busiest second", function()
	local api, world = fresh()
	local O = api.OUTGOING
	local rec = O.newRecord()
	for _, t in ipairs({ 1.0, 1.0005, 1.6, 2.0 }) do
		world.now = t
		O.timeSend(rec, "FireServer")
	end
	local t = rec.timing
	eq(t.sends, 4)
	check(math.abs(t.minGap - 0.5) < 1e-6, "min gap 0.5 ms, got " .. tostring(t.minGap))
	eq(t.maxPerSec, 3)
	eq(t.gaps[1] + t.gaps[12] + t.gaps[13], 3)
end)

test("permanent namecall hook: installed once, reused, switched per watch", function()
	local original = function(self, ...)
		return "original", ...
	end
	local installed = 0
	local installedHook
	local api, world = fresh({
		hookmetamethod = function(_, name, hook)
			assert(name == "__namecall")
			installed += 1
			installedHook = hook
			return original
		end,
	})
	local O = api.OUTGOING
	if O.ensureHook == nil then
		skip("no permanent hook on this branch; PR #14 adds it")
	end
	local shared, how = O.ensureHook()
	eq(how, "installed")
	local again, how2 = O.ensureHook()
	check(again == shared and how2 == "reused" and installed == 1, "second call reuses the same hook")
	world.method = "FireServer"
	eq(installedHook({}, 1), "original", "no watch: straight to the original")
	local remote = {}
	local ctx = { byRemote = { [remote] = O.newRecord() } }
	O.activate(shared, ctx)
	installedHook(remote, "x")
	eq(ctx.byRemote[remote].count, 1, "an active watch records")
	O.deactivate({}) -- another watch's ctx does not switch ours off
	check(shared.handler ~= nil, "foreign deactivate ignored")
	O.deactivate(ctx)
	check(shared.handler == nil, "own deactivate clears the handler")
	installedHook(remote, "y")
	eq(ctx.byRemote[remote].count, 1, "nothing recorded after the watch")
	world.genv[O.sharedKey].version = O.hookVersion + 1
	local none, why = O.ensureHook()
	check(none == nil and string.find(why, "another agent version", 1, true), "other versions are not reused")
end)

test("permanent namecall hook: unsupported executors and a failed install are reported", function()
	local api = fresh()
	if api.OUTGOING.ensureHook == nil then
		skip("no permanent hook on this branch; PR #14 adds it")
	end
	local none, why = api.OUTGOING.ensureHook()
	check(none == nil and string.find(why, "unsupported", 1, true), "no hookmetamethod")
	local api2 = fresh({
		hookmetamethod = function()
			return nil
		end,
	})
	none, why = api2.OUTGOING.ensureHook()
	check(none == nil and string.find(why, "no original", 1, true), "install failed: " .. tostring(why))
	none, why = api2.OUTGOING.ensureHook()
	check(none == nil and string.find(why, "failed earlier", 1, true), "remembered: " .. tostring(why))
end)

-- ===== Value samples (PR #14) ======================================================================================

test("SAMPLES masks names and in-server UserIds and keeps 5 rows of 8 arguments", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 123456789) } })
	local S = api.SAMPLES
	if S == nil then
		skip("no value samples on this branch; PR #14 adds them")
	end
	api.refreshPlayerNames()
	local ids = S.userIds()
	eq(S.scalar(123456789, ids), "<UserId>")
	eq(S.scalar(1234, ids), 1234)
	-- With PR #6 merged, maskText already turns the id into <Account>; either placeholder hides it.
	local owned = S.text("Bob owns plot 123456789", ids)
	check(
		owned == "<Account> owns plot <UserId>" or owned == "<Account> owns plot <Account>",
		"UserId hidden: " .. owned
	)
	eq(S.text("plot 12345", ids), "plot 12345", "numbers that are not an in-server UserId stay")
	eq(#S.text(string.rep("z", 60), ids), 40, "strings are cut to 40 bytes")
	eq(S.scalar(newInstance("Bob", "Model", world.game:FindFirstChild("Workspace")), ids), "Instance:Model Workspace/<Account>")
	local holder = { values = {} }
	for _ = 1, 7 do
		S.take(holder, table.pack(table.unpack(table.create(10, 1))), ids)
	end
	eq(#holder.values, 5)
	eq(#holder.values[1], 9)
	eq(holder.values[1][9], "<+2 args>")
	local shallow = S.value({ a = 1, b = { deep = true }, Bob = "x" }, ids)
	eq(shallow, { a = 1, b = "<table>", ["<Account>"] = "x" })
end)

-- ===== Find probe (PR #14) =========================================================================================

test("find probe matches by name, class, attribute and tag, masks paths and skips core roots", function()
	local api, world = fresh({ players = { player("Bob", "Builder", 1) } })
	if api.PROBES.find == nil then
		skip("no find probe on this branch; PR #14 adds it")
	end
	api.refreshPlayerNames()
	local ws = world.game:FindFirstChild("Workspace")
	local plot = newInstance("Bob", "Model", ws, { _attributes = { Owner = 1, Level = 3 } })
	newInstance("ChestA", "Part", plot, { _tags = { Loot = true } })
	newInstance("chestB", "MeshPart", ws, { _isA = { BasePart = true } })
	newInstance("Chest", "Frame", world.game:FindFirstChild("CoreGui"))
	world.tagged.Loot = { plot:FindFirstChild("ChestA") }
	local byName = api.PROBES.find({ name = "CHEST" }, nil)
	eq(byName.count, 2, "case-insensitive, CoreGui skipped")
	eq(byName.matches[1].path, "Workspace/<Account>/ChestA")
	eq(byName.matches[2].path, "Workspace/chestB")
	eq(api.PROBES.find({ className = "BasePart" }, nil).count, 1)
	local attr = api.PROBES.find({ attribute = "Level", attributeValue = 3 }, nil)
	eq(attr.matches[1].value, 3)
	eq(api.PROBES.find({ attribute = "Level", attributeValue = 4 }, nil).count, 0)
	eq(api.PROBES.find({ tag = "Loot" }, nil).count, 1)
	local capped, truncated = api.PROBES.find({ name = "chest", max = 1 }, nil)
	check(truncated and capped.stoppedBy == "max" and capped.count == 1, "max results")
	local ok = pcall(api.PROBES.find, {}, nil)
	check(not ok, "a find without any filter is refused")
end)

-- ===== Summary =====================================================================================================

print(
	string.format(
		"\n%d passed, %d failed, %d skipped, %d known bugs",
		counts.pass,
		counts.fail,
		counts.skip,
		counts.known
	)
)
process.exit(counts.fail > 0 and 1 or 0)
