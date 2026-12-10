-- AHL Live agent. Owner: Ahlstarr Mayijshan.
-- Streams newly loaded scripts/modules/remotes into a native-export folder that
-- `potassium_live.py` (the TUI-side receiver) tails and rebuilds incrementally.
-- Channel: append-only file batches (always) + optional WebSocket "flush" notification.
-- Options: getgenv().__AHL_LIVE_OPTIONS = {Root="AHL Live/mygame", WebSocketUrl="ws://127.0.0.1:47831",
--   PollSeconds=2, BudgetSeconds=1.5, DumpBytecodeOnFailure=true}
-- Control : getgenv().__AHL_LIVE.Stop() / .Stats()
local env = getfenv()
if type(getgenv) == "function" then
	local ok, e = pcall(getgenv)
	if ok and type(e) == "table" then
		env = e
	end
end
if type(env.__AHL_LIVE) == "table" and type(env.__AHL_LIVE.Stop) == "function" then
	pcall(env.__AHL_LIVE.Stop)
end

local HttpService = game:GetService("HttpService")
local options = env.__AHL_LIVE_OPTIONS or {}
local CONFIG = {
	Root = options.Root or ("AHL Live/" .. tostring(game.PlaceId) .. "-" .. tostring(os.time())),
	WebSocketUrl = options.WebSocketUrl,
	PollSeconds = type(options.PollSeconds) == "number" and options.PollSeconds or 2,
	BudgetSeconds = type(options.BudgetSeconds) == "number" and options.BudgetSeconds or 1.5,
	BigScriptBytes = 32 * 1024,
	FlushEvery = 20,
	FlushSeconds = 0.5,
	DumpBytecodeOnFailure = options.DumpBytecodeOnFailure ~= false,
	IncludeCore = options.IncludeCore == true, -- Roblox CorePackages/CoreGui hold ~40k engine scripts
	MaxSourceBytes = type(options.MaxSourceBytes) == "number" and options.MaxSourceBytes or (16 * 1024 * 1024),
}
local SCRIPT_CLASSES = { Script = true, LocalScript = true, ModuleScript = true }
local REMOTE_CLASSES = {
	RemoteEvent = true,
	UnreliableRemoteEvent = true,
	RemoteFunction = true,
	BindableEvent = true,
	BindableFunction = true,
}

-- JSON hardening (same contract as Potassium Decompiler.luau)
local function validUtf8(value)
	local ok, length = pcall(utf8.len, value)
	return ok and length ~= nil
end
local function safeJsonString(value, maxBytes)
	local text = tostring(value or "")
	if maxBytes and #text > maxBytes then
		local cut = maxBytes - 3
		while cut > 0 and not validUtf8(text:sub(1, cut)) do
			cut -= 1
		end
		text = text:sub(1, math.max(cut, 0)) .. "..."
	end
	if not validUtf8(text) then
		text = text:gsub("[^\32-\126\r\n\t]", "?")
	end
	return text
end
local function safeJsonNumber(value)
	if type(value) ~= "number" or value ~= value or value == math.huge or value == -math.huge then
		return 0
	end
	return value
end

local function try(fn, ...)
	local ok, a = pcall(fn, ...)
	if ok then
		return a
	end
	return nil
end

local state = { stopped = false, seq = 0, flushes = 0, failed = 0, decompiled = 0, remotes = 0, changed = 0 }
local connections = {}
local known = {} -- [Instance] = { id, rev, hash }
local knownRemotes = {}
local queue, queued = {}, {}
local buffer, remoteBuffer = {}, {}
local nextIndex, nextRemoteIndex, nextLiveId = 0, 0, 0
local lastFlush = os.clock()

local root = CONFIG.Root
do
	local parts = {}
	for segment in string.gmatch(root, "[^/\\]+") do
		table.insert(parts, segment)
		local path = table.concat(parts, "/")
		if not try(isfolder, path) then
			makefolder(path)
		end
	end
end
for _, sub in ipairs({ "sources", "bytecode" }) do
	if not try(isfolder, root .. "/" .. sub) then
		makefolder(root .. "/" .. sub)
	end
end
writefile(
	root .. "/manifest.json",
	HttpService:JSONEncode({
		schemaVersion = 2,
		format = "potassium-native-export",
		formatVersion = 1,
		live = true,
		owner = "Ahlstarr Mayijshan",
		placeId = safeJsonNumber(game.PlaceId),
	})
)
writefile(root .. "/manifest.partial.jsonl", "")
writefile(root .. "/remotes.partial.jsonl", "")

local socket
if type(CONFIG.WebSocketUrl) == "string" and CONFIG.WebSocketUrl ~= "" and type(WebSocket) == "table" then
	local ok, s = pcall(WebSocket.connect, CONFIG.WebSocketUrl)
	if ok and s then
		socket = s
		pcall(function()
			s.OnMessage:Connect(function(message)
				if message == "stop" then
					state.stopped = true
				end
			end)
		end)
	end
end

local function pathSegments(instance)
	local segments = {}
	local current = instance
	local depth = 0
	while current and current ~= game and depth < 64 do
		table.insert(segments, 1, safeJsonString(current.Name, 200))
		current = current.Parent
		depth += 1
	end
	if current ~= game then
		table.insert(segments, 1, "Nil")
	end
	return segments
end

local function writeStatus()
	local payload = {
		seq = state.seq,
		scripts = nextIndex,
		decompiled = state.decompiled,
		failed = state.failed,
		changed = state.changed,
		remotes = state.remotes,
		queue = #queue,
	}
	pcall(writefile, root .. "/live-status.json", HttpService:JSONEncode(payload))
	return payload
end

local function flush(force)
	if #buffer == 0 and #remoteBuffer == 0 then
		return
	end
	if not force and #buffer + #remoteBuffer < CONFIG.FlushEvery and os.clock() - lastFlush < CONFIG.FlushSeconds then
		return
	end
	if #buffer > 0 then
		appendfile(root .. "/manifest.partial.jsonl", table.concat(buffer, "\n") .. "\n")
		table.clear(buffer)
	end
	if #remoteBuffer > 0 then
		appendfile(root .. "/remotes.partial.jsonl", table.concat(remoteBuffer, "\n") .. "\n")
		table.clear(remoteBuffer)
	end
	state.seq += 1
	state.flushes += 1
	lastFlush = os.clock()
	local status = writeStatus()
	if socket then
		pcall(function()
			socket:Send(HttpService:JSONEncode({
				t = "flush",
				seq = state.seq,
				scripts = status.scripts,
				remotes = status.remotes,
			}))
		end)
	end
end

local function scriptHash(instance, source)
	local hash = try(getscripthash, instance)
	if type(hash) == "string" and hash ~= "" then
		return hash
	end
	return string.format("p%08x", #(source or ""))
		.. tostring(select(
			2,
			pcall(function()
				return instance:GetDebugId()
			end)
		))
end

local function processScript(instance)
	local entry = known[instance]
	local hash = try(getscripthash, instance)
	if entry and hash ~= nil and entry.hash == hash then
		return
	end
	if not entry then
		nextLiveId += 1
		entry = { id = nextLiveId, rev = 0 }
		known[instance] = entry
	else
		state.changed += 1
	end
	entry.rev += 1
	local source
	local ok, result = pcall(decompile, instance)
	if ok and type(result) == "string" and result ~= "" then
		source = result
	end
	hash = scriptHash(instance, source)
	entry.hash = hash
	nextIndex += 1
	local record = {
		index = nextIndex,
		liveId = entry.id,
		rev = entry.rev,
		name = safeJsonString(instance.Name, 200),
		className = instance.ClassName,
		robloxPath = safeJsonString(try(instance.GetFullName, instance) or instance.Name, 1000),
		pathSegments = pathSegments(instance),
		bytecodeHash = hash,
		decompiler = "potassium-live",
	}
	local big = false
	if source and #source <= CONFIG.MaxSourceBytes then
		record.status = "decompiled"
		record.sourceFile = "sources/" .. hash .. ".luau"
		record.sourceBytes = #source
		if not try(isfile, root .. "/" .. record.sourceFile) then
			writefile(root .. "/" .. record.sourceFile, source)
		end
		big = #source > CONFIG.BigScriptBytes
		state.decompiled += 1
	else
		record.status = "failed"
		record.decompiler = "none"
		record.error = safeJsonString(ok and "empty or oversized decompile output" or result, 300)
		state.failed += 1
		if CONFIG.DumpBytecodeOnFailure then
			local bytecode = try(getscriptbytecode, instance)
			if type(bytecode) == "string" and #bytecode > 0 then
				record.bytecodeFile = "bytecode/" .. hash .. ".bin"
				record.bytecodeRobloxEncoded = true
				if not try(isfile, root .. "/" .. record.bytecodeFile) then
					writefile(root .. "/" .. record.bytecodeFile, bytecode)
				end
				big = #bytecode > CONFIG.BigScriptBytes
			end
		end
	end
	table.insert(buffer, HttpService:JSONEncode(record))
	return big
end

local CORE_ROOTS = { CorePackages = true, CoreGui = true, RobloxPluginGuiService = true }
local function isCore(instance)
	local current, depth = instance, 0
	while current and depth < 64 do
		local parent = current.Parent
		if parent == game then
			return CORE_ROOTS[current.Name] == true
		end
		current = parent
		depth += 1
	end
	return false
end

local function enqueue(instance)
	if not queued[instance] and (CONFIG.IncludeCore or not isCore(instance)) then
		queued[instance] = true
		table.insert(queue, instance)
	end
end

local function noteRemote(instance)
	if knownRemotes[instance] or (not CONFIG.IncludeCore and isCore(instance)) then
		return
	end
	knownRemotes[instance] = true
	nextRemoteIndex += 1
	state.remotes += 1
	table.insert(
		remoteBuffer,
		HttpService:JSONEncode({
			index = nextRemoteIndex,
			name = safeJsonString(instance.Name, 200),
			className = instance.ClassName,
			robloxPath = safeJsonString(try(instance.GetFullName, instance) or instance.Name, 1000),
			pathSegments = pathSegments(instance),
		})
	)
end

local function classify(instance)
	local class = instance.ClassName
	if SCRIPT_CLASSES[class] then
		enqueue(instance)
	elseif REMOTE_CLASSES[class] then
		noteRemote(instance)
	end
end

-- DescendantAdded only classifies; decompile happens in the budgeted worker.
table.insert(
	connections,
	game.DescendantAdded:Connect(function(instance)
		if not state.stopped then
			pcall(classify, instance)
		end
	end)
)

local function budgetedLoop(list, fn)
	local started = os.clock()
	for i, item in ipairs(list) do
		if state.stopped then
			return
		end
		pcall(fn, item)
		if i % 100 == 0 or os.clock() - started > CONFIG.BudgetSeconds then
			task.wait()
			started = os.clock()
		end
	end
end

local function poll()
	local scripts = try(getscripts) or {}
	task.wait()
	local modules = try(getloadedmodules) or {}
	task.wait()
	budgetedLoop(scripts, function(item)
		if SCRIPT_CLASSES[item.ClassName] then
			if not known[item] then
				enqueue(item)
			end
		end
	end)
	budgetedLoop(modules, function(item)
		if not known[item] then
			enqueue(item)
		end
	end)
	-- Cheap change detection for already known scripts (hash compare, no decompile here).
	local changed = {}
	for instance, entry in pairs(known) do
		if entry.hash and not queued[instance] then
			table.insert(changed, instance)
		end
	end
	budgetedLoop(changed, function(instance)
		local hash = try(getscripthash, instance)
		if hash and hash ~= known[instance].hash then
			enqueue(instance)
		end
	end)
end

local function initialScan()
	for _, service in ipairs(game:GetChildren()) do
		if state.stopped then
			return
		end
		if not CONFIG.IncludeCore and CORE_ROOTS[service.Name] then
			continue
		end
		local descendants = try(service.GetDescendants, service) or {}
		budgetedLoop(descendants, classify)
		task.wait()
	end
end

local function worker()
	while not state.stopped do
		if #queue == 0 then
			flush(false)
			task.wait(0.25)
		else
			local started = os.clock()
			while #queue > 0 and not state.stopped do
				local instance = table.remove(queue, 1)
				queued[instance] = nil
				local ok, big = pcall(processScript, instance)
				flush(false)
				if (ok and big) or os.clock() - started > CONFIG.BudgetSeconds then
					break
				end
			end
			task.wait()
		end
	end
	flush(true)
end

task.spawn(worker)
task.spawn(function()
	initialScan()
	while not state.stopped do
		pcall(poll)
		local waited = 0
		while waited < CONFIG.PollSeconds and not state.stopped do
			task.wait(0.25)
			waited += 0.25
		end
	end
end)

local api = {}
function api.Stop()
	state.stopped = true
	for _, connection in ipairs(connections) do
		pcall(function()
			connection:Disconnect()
		end)
	end
	table.clear(connections)
	if socket then
		pcall(function()
			socket:Close()
		end)
	end
end
function api.Stats()
	return writeStatus()
end
api.Root = root
env.__AHL_LIVE = api
print("[AHL Live] streaming to workspace/" .. root)
return api
