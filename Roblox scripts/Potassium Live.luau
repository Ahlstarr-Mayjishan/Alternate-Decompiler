-- AHL Live agent. Owner: Ahlstarr Mayijshan.
-- Streams newly loaded scripts/modules/remotes into a native-export folder that
-- `potassium_live.py` (the TUI-side receiver) tails and rebuilds incrementally.
-- Channel: append-only file batches (always) + optional WebSocket "flush" notification.
-- Options: getgenv().__AHL_LIVE_OPTIONS = {Root="AHL Live/mygame", WebSocketUrl="ws://127.0.0.1:47831",
--   PollSeconds=2, BudgetSeconds=1.5, DumpBytecodeOnFailure=true, Probes=true, ProbeBudgetSeconds=1.5}
-- Probes  : read-only mailbox <Root>/probe (inspect/module/remotes/find/watch/refresh), see dev/LIVE-MODE.md
-- Observe : Observe=true (or probe `observe {on}`) passively counts S->C remote arg TYPES while you play, see dev/LIVE-MODE.md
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
	-- One folder per place: a rerun continues in it (Resume) instead of starting a new timestamped folder.
	Root = options.Root or ("AHL Live/" .. tostring(game.PlaceId)),
	Resume = options.Resume ~= false,
	-- Sources already decompiled by the Native Exporter for this place are reused by hash (no decompile).
	ReuseSourcesFrom = type(options.ReuseSourcesFrom) == "string" and options.ReuseSourcesFrom
		or ("potassium_native_decompile_" .. tostring(game.PlaceId)),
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

local state = {
	stopped = false,
	busy = false,
	phase = "initial",
	seq = 0,
	flushes = 0,
	failed = 0,
	decompiled = 0,
	remotes = 0,
	changed = 0,
	reused = 0,
	carried = 0,
}
local connections = {}
local known = {} -- [Instance] = { id, rev, hash }
local knownRemotes = {}
local observeStatusFn = nil -- set by the observer block; read by writeStatus
local queue, queued = {}, {}
local buffer, remoteBuffer = {}, {}
local nextIndex, nextRemoteIndex, nextLiveId = 0, 0, 0
local lastFlush = os.clock()

local root = CONFIG.Root
-- One id per agent run: the receiver tells a reset (teleport, server hop, restart) from an update by it.
local session = select(2, pcall(HttpService.GenerateGUID, HttpService, false))
if type(session) ~= "string" or session == "" then
	session = string.format("s%08x", math.floor(os.clock() * 1000))
end
local baseRoot = type(options.BaseRoot) == "string" and options.BaseRoot or root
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
		session = session,
	})
)
-- RESUME-BEGIN
-- Earlier runs in this folder: the manifest keeps the latest rev per liveId and the remotes, so a rerun only
-- decompiles scripts that are new or whose hash changed. A script seen again takes over its old liveId
-- (claimCarried), so the receiver's latest-rev-per-liveId compaction never shows it twice.
local carriedByPath = {} -- [robloxPath] = { {id, rev, hash, className, status, sourceFile, claimed}, ... }
local knownRemoteKeys = {} -- [className .. "|" .. robloxPath] = true

local function readJsonLines(path, decode)
	local out = {}
	local okFile, exists = pcall(isfile, path)
	if not okFile or not exists then
		return out
	end
	local okRead, text = pcall(readfile, path)
	if not okRead or type(text) ~= "string" then
		return out
	end
	local count = 0
	for line in string.gmatch(text, "[^\r\n]+") do
		local ok, value = pcall(decode, line)
		if ok and type(value) == "table" and type(value.robloxPath) == "string" then
			out[#out + 1] = value
		end
		count = count + 1
		if count % 500 == 0 then
			task.wait()
		end
	end
	return out
end

local function encodeLines(records, encode)
	local lines = {}
	for i, record in ipairs(records) do
		local ok, line = pcall(encode, record)
		if ok then
			lines[#lines + 1] = line
		end
		if i % 500 == 0 then
			task.wait()
		end
	end
	if #lines == 0 then
		return ""
	end
	return table.concat(lines, "\n") .. "\n"
end

-- Latest rev per liveId (records without one get a new id). Returns (records in liveId order, highest id).
local function compactCarry(records)
	local maxId = 0
	for _, record in ipairs(records) do
		local id = tonumber(record.liveId)
		if id and id > maxId then
			maxId = id
		end
	end
	local latest, ids = {}, {}
	for _, record in ipairs(records) do
		local id = tonumber(record.liveId)
		if not id then
			maxId = maxId + 1
			id = maxId
			record.liveId = id
		end
		local old = latest[id]
		if old == nil then
			ids[#ids + 1] = id
		end
		if old == nil or (tonumber(record.rev) or 0) >= (tonumber(old.rev) or 0) then
			latest[id] = record
		end
	end
	table.sort(ids)
	local out = {}
	for i, id in ipairs(ids) do
		local record = latest[id]
		record.index = i
		out[i] = record
	end
	return out, maxId
end

local function remoteKeyOf(record)
	return tostring(record.className) .. "|" .. tostring(record.robloxPath)
end

-- Rewrites the manifest and remotes as the compacted carry. Returns (scripts, remotes, highest liveId).
local function loadCarry(dir, decode, encode)
	local scripts, maxId = compactCarry(readJsonLines(dir .. "/manifest.partial.jsonl", decode))
	for _, record in ipairs(scripts) do
		local list = carriedByPath[record.robloxPath]
		if not list then
			list = {}
			carriedByPath[record.robloxPath] = list
		end
		list[#list + 1] = {
			id = record.liveId,
			rev = tonumber(record.rev) or 1,
			hash = record.bytecodeHash,
			className = record.className,
			status = record.status,
			sourceFile = record.sourceFile,
		}
	end
	local remotes = {}
	for _, record in ipairs(readJsonLines(dir .. "/remotes.partial.jsonl", decode)) do
		local key = remoteKeyOf(record)
		if not knownRemoteKeys[key] then
			knownRemoteKeys[key] = true
			remotes[#remotes + 1] = record
			record.index = #remotes
		end
	end
	writefile(dir .. "/manifest.partial.jsonl", encodeLines(scripts, encode))
	writefile(dir .. "/remotes.partial.jsonl", encodeLines(remotes, encode))
	return scripts, remotes, maxId
end

-- The earlier run's entry for this path and class, once per instance (duplicate siblings each get their own).
local function claimCarried(path, className)
	local list = carriedByPath[path]
	if not list then
		return nil
	end
	for _, prior in ipairs(list) do
		if not prior.claimed and prior.className == className then
			prior.claimed = true
			return prior
		end
	end
	return nil
end

-- A source written earlier for this exact bytecode hash, here or in the Native Exporter folder of this place.
local function cachedSource(hash, dirs, maxBytes)
	if type(hash) ~= "string" or not string.match(hash, "^[%w_%-]+$") then
		return nil
	end
	for _, dir in ipairs(dirs) do
		local path = dir .. "/sources/" .. hash .. ".luau"
		local okFile, exists = pcall(isfile, path)
		if okFile and exists then
			local okRead, text = pcall(readfile, path)
			if okRead and type(text) == "string" and text ~= "" and #text <= maxBytes then
				return text
			end
		end
	end
	return nil
end
-- RESUME-END

if CONFIG.Resume then
	local scripts, remotes, maxId = loadCarry(root, function(line)
		return HttpService:JSONDecode(line)
	end, function(value)
		return HttpService:JSONEncode(value)
	end)
	nextIndex, nextLiveId, nextRemoteIndex = #scripts, maxId, #remotes
	state.carried = #scripts
	if #scripts > 0 or #remotes > 0 then
		print(
			("[AHL Live] continuing in %s: %d scripts, %d remotes from earlier runs"):format(root, #scripts, #remotes)
		)
	end
else
	writefile(root .. "/manifest.partial.jsonl", "")
	writefile(root .. "/remotes.partial.jsonl", "")
end
if not try(isfile, root .. "/evidence.partial.jsonl") then
	pcall(writefile, root .. "/evidence.partial.jsonl", "")
end
-- Place-change pointer: the receiver reads <BaseRoot>/follow.json (the folder it was started on) and watches `root`.
-- Root == BaseRoot points to itself so returning to the original place switches the receiver back.
do
	local okBase = true
	if baseRoot ~= root then
		local parts = {}
		for segment in string.gmatch(baseRoot, "[^/\\]+") do
			table.insert(parts, segment)
			local path = table.concat(parts, "/")
			if not try(isfolder, path) then
				okBase = pcall(makefolder, path) and okBase
			end
		end
	end
	if okBase then
		pcall(
			writefile,
			baseRoot .. "/follow.json",
			HttpService:JSONEncode({ root = root, session = session, placeId = safeJsonNumber(game.PlaceId) })
		)
	end
end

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
		session = session,
		placeId = safeJsonNumber(game.PlaceId),
		phase = state.phase,
		seq = state.seq,
		scripts = nextIndex,
		decompiled = state.decompiled,
		failed = state.failed,
		changed = state.changed,
		remotes = state.remotes,
		queue = #queue,
		reused = state.reused,
		carried = state.carried,
	}
	if observeStatusFn then
		local okObserve, observe = pcall(observeStatusFn)
		if okObserve then
			payload.observe = observe
		end
	end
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

local SOURCE_DIRS = { root, CONFIG.ReuseSourcesFrom }

local function decompileFailureText(value: any): string?
	if type(value) ~= "string" then
		return nil
	end
	local matched: string? = nil
	local comments = 0
	for line in (value .. "\n"):gmatch("([^\r\n]*)\r?\n") do
		local trimmed = line:match("^%s*(.-)%s*$") or ""
		if trimmed ~= "" then
			if trimmed:sub(1, 2) == "--" then
				comments += 1
				if comments <= 12 then
					local lower = string.lower(trimmed:sub(1, 256))
					if
						lower:match("^%-%-.*failed to decompile")
						or lower:match("^%-%-.*decompilation failed")
						or lower:match("^%-%-.*deserialization failed")
						or lower:match("^%-%-.*decompiler error")
						or lower:match("^%-%-.*empty bytecode")
						or lower:match("^%-%-.*https://lua%.expert/")
					then
						matched = trimmed:sub(1, 200)
					end
				end
			else
				return nil
			end
		end
	end
	return matched
end

local function processScript(instance)
	local entry = known[instance]
	local hash = try(getscripthash, instance)
	if entry and hash ~= nil and entry.hash == hash then
		return
	end
	local robloxPath = safeJsonString(try(instance.GetFullName, instance) or instance.Name, 1000)
	if not entry then
		local prior = claimCarried(robloxPath, instance.ClassName)
		if prior then
			entry = { id = prior.id, rev = prior.rev, hash = prior.hash }
			known[instance] = entry
			if
				hash ~= nil
				and prior.hash == hash
				and prior.status == "decompiled"
				and type(prior.sourceFile) == "string"
				and try(isfile, root .. "/" .. prior.sourceFile)
			then
				state.reused += 1
				return -- unchanged since an earlier run: its record is already in the manifest
			end
			state.changed += 1
		else
			nextLiveId += 1
			entry = { id = nextLiveId, rev = 0 }
			known[instance] = entry
		end
	else
		state.changed += 1
	end
	entry.rev += 1
	local source = cachedSource(hash, SOURCE_DIRS, CONFIG.MaxSourceBytes)
	if source and decompileFailureText(source) then
		source = nil -- an earlier run saved a failure banner as the source: decompile again
	end
	local reusedSource = source ~= nil
	local ok, result = true, nil
	local failedBanner = nil
	if not source then
		ok, result = pcall(decompile, instance)
		failedBanner = if ok and type(result) == "string" then decompileFailureText(result) else nil
		if ok and type(result) == "string" and result ~= "" and not failedBanner then
			source = result
		end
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
		robloxPath = robloxPath,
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
		if reusedSource then
			record.cached = true
			state.reused += 1
		else
			state.decompiled += 1
		end
	else
		record.status = "failed"
		record.decompiler = "none"
		record.error = safeJsonString(failedBanner or (ok and "empty or oversized decompile output" or result), 300)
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
	local robloxPath = safeJsonString(try(instance.GetFullName, instance) or instance.Name, 1000)
	local key = remoteKeyOf({ className = instance.ClassName, robloxPath = robloxPath })
	if knownRemoteKeys[key] then
		return -- already in remotes.partial.jsonl (earlier run or a same-named sibling)
	end
	knownRemoteKeys[key] = true
	nextRemoteIndex += 1
	state.remotes += 1
	table.insert(
		remoteBuffer,
		HttpService:JSONEncode({
			index = nextRemoteIndex,
			name = safeJsonString(instance.Name, 200),
			className = instance.ClassName,
			robloxPath = robloxPath,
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
				state.busy = true
				local ok, big = pcall(processScript, instance)
				state.busy = false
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
	if not state.stopped then
		-- "steady" means the first full stream is on disk: the receiver builds its generation only now.
		local deadline = os.clock() + 120
		while (#queue > 0 or state.busy) and not state.stopped and os.clock() < deadline do
			task.wait(0.25)
		end
		flush(true)
		state.phase = "steady"
		writeStatus()
	end
	while not state.stopped do
		pcall(poll)
		local waited = 0
		while waited < CONFIG.PollSeconds and not state.stopped do
			task.wait(0.25)
			waited += 0.25
		end
	end
end)

-- ===== Live probes: read-only, whitelisted, budgeted. File mailbox under <root>/probe =====
-- Request  : probe/req-<id>.json   {id, kind, args}        (written by the MCP, deleted here after reading)
-- Response : probe/res-<id>.json   {id, ok, result|error, elapsedMs, truncated} (written once, deleted by the MCP)
-- Heartbeat: probe/agent.json rewritten every 2 s. Probes never fire remotes, write properties or require unloaded modules.
local PROBE_VERSION = 1
local PROBE_DIR = root .. "/probe"
local PROBE_BUDGET = type(options.ProbeBudgetSeconds) == "number" and options.ProbeBudgetSeconds or 1.5
local PROBE_SLICE = 0.01
local REFRESH_MAX_BYTES = 256 * 1024
local MAX_RESPONSE_BYTES = 700 * 1024
local Players = game:GetService("Players")
local probeCapabilities = {
	decompile = type(decompile) == "function",
	getloadedmodules = type(getloadedmodules) == "function",
	hookmetamethod = type(hookmetamethod) == "function" and type(getnamecallmethod) == "function",
	listfiles = type(listfiles) == "function",
	delfile = type(delfile) == "function",
}
local probesEnabled = options.Probes ~= false
	and probeCapabilities.listfiles
	and probeCapabilities.delfile
	and type(readfile) == "function"
local probeReason = "ok"
if options.Probes == false then
	probeReason = "disabled by options.Probes=false"
elseif not probesEnabled then
	probeReason = "listfiles/delfile/readfile missing"
end
-- ===== Teleport persistence: queue this agent so it resumes after a teleport =====
-- queue_on_teleport runs the queued code once, after the next teleport. That code waits for the new place,
-- restores the ORIGINAL options (JSON literal embedded below) and runs AgentFile again, which queues itself.
local PERSIST_TELEPORT = options.PersistTeleport ~= false
local AGENT_FILE = type(options.AgentFile) == "string" and options.AgentFile or "Potassium Live.luau"
local teleportQueue = (type(queue_on_teleport) == "function" and queue_on_teleport)
	or (type(queueonteleport) == "function" and queueonteleport)
	or nil
local teleportArmed, teleportReason = false, "off"
if not PERSIST_TELEPORT then
	teleportReason = "off (PersistTeleport=false)"
elseif not teleportQueue then
	teleportReason = "off (no queue_on_teleport)"
elseif type(getgenv) ~= "function" then
	teleportReason = "off (no getgenv)"
else
	local okFile, hasFile = pcall(isfile, AGENT_FILE)
	if not (okFile and hasFile == true) then
		teleportReason = "off (AgentFile not found)"
		print(
			'[AHL Live] teleport persistence is off: set AgentFile to the workspace path of this script (currently "'
				.. AGENT_FILE
				.. '")'
		)
	else
		-- Only JSON-serializable options are carried (functions and Instances are skipped).
		local carried = {}
		for key, value in pairs(options) do
			local kind = type(value)
			if type(key) == "string" and (kind == "string" or kind == "number" or kind == "boolean") then
				carried[key] = value
			end
		end
		carried.Root = CONFIG.Root
		carried.AgentFile = AGENT_FILE
		-- Root of the first agent in the chain and its place: no "-<PlaceId>" suffix accumulates across hops.
		carried.BaseRoot = type(options.BaseRoot) == "string" and options.BaseRoot or CONFIG.Root
		carried.BasePlaceId = type(options.BasePlaceId) == "number" and options.BasePlaceId or game.PlaceId
		local okJson, json = pcall(HttpService.JSONEncode, HttpService, carried)
		if not okJson then
			teleportReason = "off (options not JSON-encodable)"
		else
			local code = "if not game:IsLoaded() then game.Loaded:Wait() end\n"
				.. 'local HttpService = game:GetService("HttpService")\n'
				.. "local opts = HttpService:JSONDecode("
				.. string.format("%q", json)
				.. ")\n"
				.. 'if type(opts.BaseRoot) == "string" and type(opts.BasePlaceId) == "number" then opts.Root = (game.PlaceId == opts.BasePlaceId) and opts.BaseRoot or (opts.BaseRoot .. "-" .. tostring(game.PlaceId)) end\n'
				.. "getgenv().__AHL_LIVE_OPTIONS = opts\n"
				.. "local okRun, runErr = pcall(function()\n"
				.. "\tlocal chunk, compileErr = loadstring(readfile("
				.. string.format("%q", AGENT_FILE)
				.. "))\n"
				.. "\tif not chunk then error(compileErr, 0) end\n"
				.. "\tchunk()\n"
				.. "end)\n"
				.. 'if okRun then print("[AHL Live] resumed after teleport") else print("[AHL Live] resume failed: " .. tostring(runErr)) end\n'
			local okQueue, queueErr = pcall(teleportQueue, code)
			if okQueue then
				teleportArmed = true
			else
				teleportReason = "off (queue failed: " .. safeJsonString(tostring(queueErr), 80) .. ")"
			end
		end
	end
end
probeCapabilities.persistTeleport = teleportArmed

local PROBES = {}
local playerNames = {}
local watchActive = false
local hookBroken = false

if not try(isfolder, PROBE_DIR) then
	pcall(makefolder, PROBE_DIR)
end

-- Names, display names and UserIds of every player seen in this session (sticky: a player who left can still name a path, for
-- example a tool remote under their character or a plot folder). Rebuilt from the current players once it passes the cap, so the
-- per-path masking cost stays bounded.
local playerIds = {}
local knownPlayerKeys = 0
local MAX_KNOWN_PLAYER_KEYS = 300
local MASK = "<Account>"

-- DisplayNames are free-form and not unique: the exporter never treats Luau keywords, Roblox globals, service names or
-- common member names as identities. Live Mode skips the same words, so "PlayerData" is not masked for a player whose
-- DisplayName is "Data" and live paths keep matching the exported graph. Keep in sync with displayNameSkip in
-- dev/Potassium Decompiler.luau and DISPLAY_STOPLIST in dev/scripts/potassium_ref_pkg/privacy.py (a test pins all three).
local displayNameSkip = {}
for word in
	([[and break do else elseif end false for function if in local nil not or repeat return then true until while
	continue export type typeof game workspace script plugin shared require print warn error pcall xpcall spawn delay wait
	tick time os math string table task enum instance vector vector2 vector3 cframe color3 udim udim2 brickcolor tweeninfo
	random bit32 utf8 coroutine debug buffer next pairs ipairs select unpack tostring tonumber assert setmetatable
	getmetatable rawget rawset players lighting replicatedstorage replicatedfirst serverstorage serverscriptservice
	starterplayer startergui starterpack soundservice teams chat runservice httpservice tweenservice debris
	userinputservice contextactionservice collectionservice marketplaceservice textchatservice physicsservice
	player character humanoid health animate name value parent text title tool part model folder main data stats level
	coins cash gold team new red blue green admin owner default none]]):gmatch("%S+")
do
	displayNameSkip[word] = true
end

-- playerNames as a list, longest first (ties by text), rebuilt lazily after the set changes: maskText must replace "Bobby"
-- before "Bob", or "Bobby" would become "<Account>by" and still show part of the longer name.
local maskOrder = nil

local function rememberPlayerKey(set, key)
	if not set[key] then
		set[key] = true
		knownPlayerKeys += 1
		if set == playerNames then
			maskOrder = nil
		end
	end
end

local function refreshPlayerNames()
	if knownPlayerKeys > MAX_KNOWN_PLAYER_KEYS then
		table.clear(playerNames)
		maskOrder = nil
		table.clear(playerIds)
		knownPlayerKeys = 0
	end
	for _, player in ipairs(try(Players.GetPlayers, Players) or {}) do
		local name = try(function()
			return player.Name
		end)
		local display = try(function()
			return player.DisplayName
		end)
		local userId = try(function()
			return player.UserId
		end)
		if type(name) == "string" and name ~= "" then
			rememberPlayerKey(playerNames, name)
		end
		if type(display) == "string" and #display >= 3 and not displayNameSkip[string.lower(display :: any)] then
			rememberPlayerKey(playerNames, display)
		end
		if type(userId) == "number" and userId > 0 and userId == math.floor(userId :: any) then
			rememberPlayerKey(playerIds, string.format("%d", userId))
		end
	end
end

local function maskName(name)
	if playerNames[name] or playerIds[name] then
		return MASK
	end
	return name
end

local function maskText(text)
	-- The placeholder is parked as \1 first: a name that is part of "<Account>" (e.g. "Acc") must not rewrite it, and masking twice
	-- stays idempotent.
	text = string.gsub(text, MASK, "\1")
	if maskOrder == nil then
		maskOrder = {}
		for name in pairs(playerNames) do
			if #name >= 3 then
				table.insert(maskOrder, name)
			end
		end
		table.sort(maskOrder, function(a, b)
			if #a ~= #b then
				return #a > #b
			end
			return a < b
		end)
	end
	for _, name in ipairs(maskOrder) do
		local escaped = string.gsub(name, "%W", "%%%0")
		text = string.gsub(text, escaped, "\1")
	end
	for id in pairs(playerIds) do
		-- UserIds inside names such as Plot_123456789; whole digit runs only. Short ids only match a whole path segment (maskName).
		if #id >= 5 then
			text = string.gsub(text, "%f[%d]" .. id .. "%f[%D]", "\1")
		end
	end
	return (string.gsub(text, "\1", MASK))
end

local function maskedPath(instance)
	local segments = {}
	local current, depth = instance, 0
	while current and current ~= game and depth < 64 do
		table.insert(segments, 1, maskName(safeJsonString(current.Name, 120)))
		current = current.Parent
		depth += 1
	end
	if current ~= game then
		table.insert(segments, 1, "Nil")
	end
	-- segment-exact masking above, then names embedded in a segment ("Plot_<name>", "<name>'s Tycoon")
	return maskText(table.concat(segments, "/"))
end

-- Work is sliced: yield every PROBE_SLICE of compute; `limit` caps total compute seconds, 4x that caps wall time.
local function newBudget(limit)
	local now = os.clock()
	return { work = 0, slice = now, started = now, limit = limit, spent = false }
end

local function over(b)
	if b == nil then
		return false
	end
	if b.spent then
		return true
	end
	local now = os.clock()
	if now - b.slice >= PROBE_SLICE then
		b.work += now - b.slice
		if b.work > b.limit or now - b.started > b.limit * 4 then
			b.spent = true
			return true
		end
		task.wait()
		b.slice = os.clock()
	end
	return false
end

local function clampInt(value, lo, hi, default)
	if type(value) ~= "number" or value ~= value then
		return default
	end
	return math.max(lo, math.min(hi, math.floor(value)))
end

local function round2(value)
	return math.floor(safeJsonNumber(value) * 100 + 0.5) / 100
end

local function resolvePath(path)
	if type(path) ~= "string" or path == "" or #path > 500 then
		return nil, "invalid path"
	end
	local parts = {}
	local pattern = (string.find(path, "[/\\]") ~= nil) and "[^/\\]+" or "[^%.]+"
	for part in string.gmatch(path, pattern) do
		table.insert(parts, part)
	end
	if parts[1] == "game" then
		table.remove(parts, 1)
	end
	local current = game
	for i, part in ipairs(parts) do
		local found
		if part == "<LocalPlayer>" and i == 1 then
			found = Players.LocalPlayer
			if not found then
				return nil, "LocalPlayer not available"
			end
		elseif current == Players and (part == "<Account>" or part == "<LocalPlayer>" or playerNames[part]) then
			found = Players.LocalPlayer
		else
			found = current:FindFirstChild(part)
		end
		if not found then
			return nil, "not found at segment " .. i .. " (" .. safeJsonString(maskText(part), 60) .. ")"
		end
		current = found
	end
	return current
end

local function countKeys(tbl, cap)
	local count = 0
	for _ in next, tbl do
		count += 1
		if count >= cap then
			break
		end
	end
	return count
end

local function sanitizeValue(value, depth, maxDepth, maxKeys, strMax, seen, b)
	local t = typeof(value)
	if t == "string" then
		return maskText(safeJsonString(value, strMax))
	elseif t == "number" then
		return safeJsonNumber(value)
	elseif t == "boolean" then
		return value
	elseif t == "nil" then
		return nil
	elseif t == "function" then
		return "<function>"
	elseif t == "Instance" then
		return maskedPath(value)
	elseif t == "table" then
		if seen[value] then
			return "<cycle>"
		end
		if depth >= maxDepth then
			local n = countKeys(value, 200)
			return "table{" .. n .. (n >= 200 and "+" or "") .. " keys}"
		end
		seen[value] = true
		local keys, total = {}, 0
		for k in next, value do
			total += 1
			if total <= maxKeys then
				table.insert(keys, k)
			elseif total >= 5000 or over(b) then
				break
			end
		end
		local more = total - #keys
		local len = rawlen(value)
		local out
		if len > 0 and len == total then
			out = {}
			for i = 1, math.min(len, maxKeys) do
				if over(b) then
					break
				end
				local item = sanitizeValue(rawget(value, i), depth + 1, maxDepth, maxKeys, strMax, seen, b)
				if item == nil then
					item = "<nil>"
				end
				out[i] = item
			end
			if more > 0 then
				table.insert(out, "<+" .. more .. " more>")
			end
		else
			local names = {}
			for _, k in ipairs(keys) do
				local label = typeof(k) == "string" and safeJsonString(k, 80)
					or ("[" .. safeJsonString(tostring(k), 60) .. "]")
				table.insert(names, { label = maskText(label), key = k })
			end
			table.sort(names, function(x, y)
				return x.label < y.label
			end)
			out = {}
			for _, entry in ipairs(names) do
				if over(b) then
					break
				end
				local item = sanitizeValue(rawget(value, entry.key), depth + 1, maxDepth, maxKeys, strMax, seen, b)
				if item ~= nil then
					out[entry.label] = item
				end
			end
			if more > 0 then
				out["<more>"] = more
			end
		end
		seen[value] = nil
		return out
	elseif
		t == "Vector3"
		or t == "Vector2"
		or t == "Color3"
		or t == "UDim2"
		or t == "BrickColor"
		or t == "EnumItem"
	then
		return safeJsonString(tostring(value), 80)
	end
	return "<" .. t .. ">"
end

local function shapeOf(packed)
	local out = {}
	for i = 1, math.min(packed.n, 12) do
		local value = packed[i]
		local t = typeof(value)
		if t == "table" then
			local n = countKeys(value, 200)
			t = "table{" .. n .. (n >= 200 and "+" or "") .. " keys}"
		end
		out[i] = t
	end
	return out
end

local function sampleOf(packed)
	local out = {}
	for i = 1, math.min(packed.n, 8) do
		local item = sanitizeValue(packed[i], 0, 1, 10, 120, {}, nil)
		if item == nil then
			item = "<nil>"
		end
		out[i] = item
	end
	return out
end

-- SAMPLES-BEGIN
-- Opt-in value samples for `watch` (`sampleValues=true`, default off): at most 5 per remote and direction, kept ONLY in the
-- probe reply (never written to evidence.partial.jsonl). Numbers, booleans and short strings; EnumItem as its name;
-- Instance as class + masked path; a table as a shallow view (up to 8 sorted keys, nested values reduced to their type);
-- any other type only as <Type>. Player names and display names (maskText) and the UserIds of players in the server
-- are masked. Called from signal handlers and the namecall hook: no I/O, no yield, bounded work.
local SAMPLES = { max = 5, maxArgs = 8, strMax = 40, maxKeys = 8 }

function SAMPLES.userIds()
	local ids = {}
	for _, player in ipairs(try(Players.GetPlayers, Players) or {}) do
		local id = try(function()
			return player.UserId
		end)
		if type(id) == "number" and id > 0 then
			ids[id] = true
		end
	end
	return ids
end

function SAMPLES.text(value, ids)
	local text = maskText(safeJsonString(value, 400))
	text = string.gsub(text, "%d+", function(run)
		if #run >= 5 and ids[tonumber(run)] then
			return "<UserId>"
		end
		return nil
	end)
	return safeJsonString(text, SAMPLES.strMax)
end

function SAMPLES.scalar(value, ids)
	local t = typeof(value)
	if t == "number" then
		if ids[value] then
			return "<UserId>"
		end
		return safeJsonNumber(value)
	elseif t == "boolean" then
		return value
	elseif t == "nil" then
		return "<nil>"
	elseif t == "string" then
		return SAMPLES.text(value, ids)
	elseif t == "EnumItem" then
		return safeJsonString(tostring(value), 80)
	elseif t == "Instance" then
		local class = try(function()
			return value.ClassName
		end) or "Instance"
		return "Instance:" .. safeJsonString(class, 40) .. " " .. maskedPath(value)
	end
	return nil
end

function SAMPLES.value(value, ids)
	local scalar = SAMPLES.scalar(value, ids)
	if scalar ~= nil then
		return scalar
	end
	local t = typeof(value)
	if t ~= "table" then
		return "<" .. t .. ">"
	end
	local keys, total = {}, 0
	for k in next, value do
		total += 1
		if #keys < 40 then
			table.insert(keys, k)
		end
		if total >= 200 then
			break
		end
	end
	local names = {}
	for _, k in ipairs(keys) do
		local label = type(k) == "string" and SAMPLES.text(k, ids) or ("[" .. safeJsonString(tostring(k), 20) .. "]")
		table.insert(names, { label = label, key = k })
	end
	table.sort(names, function(x, y)
		return x.label < y.label
	end)
	local out = {}
	for i = 1, math.min(#names, SAMPLES.maxKeys) do
		local item = rawget(value, names[i].key)
		local shown = SAMPLES.scalar(item, ids)
		out[names[i].label] = shown ~= nil and shown or ("<" .. typeof(item) .. ">")
	end
	if total > SAMPLES.maxKeys then
		out["<keys>"] = total >= 200 and "200+" or total
	end
	return out
end

-- Appends one sample (the call's arguments) to `holder.values` until SAMPLES.max.
function SAMPLES.take(holder, packed, ids)
	local values = holder.values
	if values == nil or #values >= SAMPLES.max then
		return
	end
	local row = {}
	for i = 1, math.min(packed.n, SAMPLES.maxArgs) do
		row[i] = SAMPLES.value(packed[i], ids)
	end
	if packed.n > SAMPLES.maxArgs then
		row[SAMPLES.maxArgs + 1] = "<+" .. tostring(packed.n - SAMPLES.maxArgs) .. " args>"
	end
	table.insert(values, row)
end

-- Keeps values on the first `keep` rows only, then drops them all if the rows would still encode above `limitBytes`
-- (the whole probe reply must stay under MAX_RESPONSE_BYTES). Returns true when values were dropped for size.
function SAMPLES.trim(rows, keep, limitBytes)
	local function strip(row)
		row.values = nil
		if type(row.outgoing) == "table" then
			row.outgoing.values = nil
		end
	end
	for i = keep + 1, #rows do
		strip(rows[i])
	end
	local ok, encoded = pcall(HttpService.JSONEncode, HttpService, rows)
	if ok and #encoded <= limitBytes then
		return false
	end
	for _, row in ipairs(rows) do
		strip(row)
	end
	return true
end
-- SAMPLES-END

-- Persisted live evidence: per remote and direction, TYPES ONLY (never values), appended to <root>/evidence.partial.jsonl.
-- The receiver compacts it into stage/live-evidence.json and the analyzer fuses it into the next generation's protocol.
-- EVIDENCE-BEGIN
local EVIDENCE = {
	file = root .. "/evidence.partial.jsonl",
	capBytes = 2 * 1024 * 1024,
	bytes = 0,
	maxSlots = 12,
	maxTagsPerSlot = 6,
}
if try(isfile, EVIDENCE.file) and type(readfile) == "function" then
	EVIDENCE.bytes = #(try(readfile, EVIDENCE.file) or "")
end

function EVIDENCE.typeTag(value)
	local t = typeof(value)
	if t == "Instance" then
		local class = try(function()
			return value.ClassName
		end)
		return "Instance:" .. string.gsub(safeJsonString(class or "Instance", 40), "[^%w_]", "_")
	end
	return (string.gsub(safeJsonString(t, 40), "[^%w_]", "_"))
end

function EVIDENCE.new()
	return { count = 0, arities = {}, slots = {} }
end

function EVIDENCE.note(ev, packed)
	ev.count += 1
	if #ev.arities < 8 and not table.find(ev.arities, packed.n) then
		table.insert(ev.arities, packed.n)
	end
	for i = 1, math.min(packed.n, EVIDENCE.maxSlots) do
		local slot = ev.slots[i]
		if not slot then
			slot = { tags = {}, n = 0 }
			ev.slots[i] = slot
		end
		local tag = EVIDENCE.typeTag(packed[i])
		if not slot.tags[tag] then
			if slot.n < EVIDENCE.maxTagsPerSlot then
				slot.tags[tag] = true
				slot.n += 1
			elseif not slot.tags["other"] then
				slot.tags["other"] = true
			end
		end
	end
end

function EVIDENCE.types(ev)
	local out = {}
	local top = 0
	for i in pairs(ev.slots) do
		top = math.max(top, i)
	end
	for i = 1, top do
		local names = {}
		local slot = ev.slots[i]
		if slot then
			for tag in pairs(slot.tags) do
				table.insert(names, tag)
			end
		end
		table.sort(names)
		out[i] = #names > 0 and table.concat(names, "|") or "nil"
	end
	return out
end

function EVIDENCE.line(path, className, direction, ev)
	local arities = table.clone(ev.arities)
	table.sort(arities)
	return HttpService:JSONEncode({
		kind = "argShape",
		path = maskText(safeJsonString(path, 400)),
		className = className,
		direction = direction,
		count = ev.count,
		arities = arities,
		types = EVIDENCE.types(ev),
		session = session,
	})
end

-- Listener-state line (TYPES-free metadata): why a remote has no runtime events. state is connected | no-listener | released.
function EVIDENCE.listenerLine(path, className, state, checks)
	return HttpService:JSONEncode({
		kind = "listener",
		path = maskText(safeJsonString(path, 400)),
		className = className,
		direction = "S->C",
		state = state,
		checks = safeJsonNumber(checks),
		at = os.time(),
		session = session,
	})
end

-- Timing line (counts and bucket histograms only, no values). One per outgoing remote per watch: the receiver sums them.
function EVIDENCE.timingLine(path, className, t)
	local line = {
		kind = "timing",
		path = maskText(safeJsonString(path, 400)),
		className = className,
		direction = "C->S",
		sends = safeJsonNumber(t.sends),
		gaps = t.gaps,
		maxPerSec = safeJsonNumber(t.maxPerSec),
		session = session,
	}
	if t.minGap then
		line.minGapMs = safeJsonNumber(math.floor(t.minGap * 1000 + 0.5) / 1000)
	end
	if t.starts > 0 then
		line.starts = safeJsonNumber(t.starts)
		line.done = safeJsonNumber(t.done)
		line.rtt = t.rtt
	end
	return HttpService:JSONEncode(line)
end

-- Appends as many whole lines as fit under the cap; returns how many were written.
function EVIDENCE.append(lines)
	local fit, size = {}, 0
	for _, line in ipairs(lines) do
		if EVIDENCE.bytes + size + #line + 1 > EVIDENCE.capBytes then
			break
		end
		table.insert(fit, line)
		size += #line + 1
	end
	if #fit == 0 then
		return 0
	end
	local text = table.concat(fit, "\n") .. "\n"
	local ok = false
	if type(appendfile) == "function" then
		ok = pcall(appendfile, EVIDENCE.file, text)
	elseif type(readfile) == "function" then
		local readOk, current = pcall(readfile, EVIDENCE.file)
		if not readOk or type(current) ~= "string" then
			current = ""
		end
		if #current + #text <= EVIDENCE.capBytes then
			ok = pcall(writefile, EVIDENCE.file, current .. text)
		end
	end
	if not ok then
		return 0
	end
	EVIDENCE.bytes += #text
	return #fit
end

-- records: watch records whose `ev` (S->C) and `outgoing.ev` (C->S) hold the observations.
function EVIDENCE.flush(records)
	local lines = {}
	for _, record in ipairs(records) do
		local class = record.className
		if
			record.path and (class == "RemoteEvent" or class == "UnreliableRemoteEvent" or class == "RemoteFunction")
		then
			if class ~= "RemoteFunction" and record.ev and record.ev.count > 0 then
				pcall(function()
					table.insert(lines, EVIDENCE.line(record.path, class, "S->C", record.ev))
				end)
			end
			if record.outgoing and record.outgoing.ev.count > 0 then
				pcall(function()
					table.insert(lines, EVIDENCE.line(record.path, class, "C->S", record.outgoing.ev))
				end)
			end
		end
	end
	local ok, written = pcall(EVIDENCE.append, lines)
	written = ok and written or 0
	local timingLines = {}
	for _, record in ipairs(records) do
		local out = record.outgoing
		if out and out.timing and out.timing.sends > 0 and record.path then
			pcall(function()
				table.insert(timingLines, EVIDENCE.timingLine(record.path, record.className, out.timing))
			end)
		end
	end
	if #timingLines > 0 then
		local okTiming, writtenTiming = pcall(EVIDENCE.append, timingLines)
		written += okTiming and writtenTiming or 0
	end
	-- Watch targets that were skipped (or connected) by the queue guard also report their listener state.
	local listenerLines = {}
	for _, record in ipairs(records) do
		if record.path and record.listener and record.className ~= "RemoteFunction" then
			pcall(function()
				table.insert(listenerLines, EVIDENCE.listenerLine(record.path, record.className, record.listener, 1))
			end)
		end
	end
	if #listenerLines > 0 then
		local okListener, writtenListener = pcall(EVIDENCE.append, listenerLines)
		written += okListener and writtenListener or 0
	end
	return written
end
-- EVIDENCE-END

local function recordCall(record, packed)
	record.count += 1
	pcall(EVIDENCE.note, record.ev, packed)
	if record.count == 1 then
		record.shape = shapeOf(packed)
	end
	if #record.arities < 5 and not table.find(record.arities, packed.n) then
		table.insert(record.arities, packed.n)
	end
	if #record.samples < 3 then
		table.insert(record.samples, sampleOf(packed))
	end
end

local function newRecord()
	return { count = 0, shape = {}, arities = {}, samples = {}, ev = EVIDENCE.new() }
end

local function sortedChildren(instance)
	local kids = instance:GetChildren()
	if #kids <= 1000 then
		table.sort(kids, function(x, y)
			if x.Name ~= y.Name then
				return x.Name < y.Name
			end
			return x.ClassName < y.ClassName
		end)
	end
	return kids
end

local function listChildren(instance, depth, maxChildren, b, counter)
	local kids = sortedChildren(instance)
	local list = {}
	for i = 1, math.min(#kids, maxChildren) do
		if over(b) or counter.nodes >= 300 then
			counter.cut = true
			break
		end
		counter.nodes += 1
		local kid = kids[i]
		local entry = {
			name = maskText(maskName(safeJsonString(kid.Name, 120))),
			className = kid.ClassName,
			childCount = #kid:GetChildren(),
		}
		if depth > 1 and entry.childCount > 0 then
			entry.children = listChildren(kid, depth - 1, maxChildren, b, counter)
		end
		table.insert(list, entry)
	end
	return list, #kids
end

local function keyProps(instance)
	local props = {}
	local function put(key, fn)
		local ok, value = pcall(fn)
		if ok and value ~= nil then
			props[key] = value
		end
	end
	if instance:IsA("ValueBase") then
		put("Value", function()
			return sanitizeValue(instance.Value, 0, 0, 20, 200, {}, nil)
		end)
	end
	if instance:IsA("BaseScript") then
		put("Enabled", function()
			return instance.Enabled
		end)
		put("Disabled", function()
			return instance.Disabled
		end)
		put("RunContext", function()
			return instance.RunContext.Name
		end)
	end
	if instance:IsA("LuaSourceContainer") then
		put("hash", function()
			local hash = getscripthash(instance)
			return type(hash) == "string" and hash or nil
		end)
	end
	if instance:IsA("GuiObject") then
		put("Visible", function()
			return instance.Visible
		end)
	end
	if instance:IsA("Humanoid") then
		for _, key in ipairs({ "WalkSpeed", "JumpPower", "Health", "MaxHealth" }) do
			put(key, function()
				return round2(instance[key])
			end)
		end
	end
	if instance:IsA("BasePart") then
		put("Anchored", function()
			return instance.Anchored
		end)
		put("CanCollide", function()
			return instance.CanCollide
		end)
		put("Position", function()
			local p = instance.Position
			return { round2(p.X), round2(p.Y), round2(p.Z) }
		end)
	end
	return props
end

PROBES.inspect = function(args, b)
	local instance, err = resolvePath(args.path)
	if not instance then
		error(err, 0)
	end
	local depth = clampInt(args.depth, 0, 3, 1)
	local maxChildren = clampInt(args.maxChildren, 1, 60, 40)
	local node = {
		name = instance == game and "game" or maskText(maskName(safeJsonString(instance.Name, 120))),
		className = instance.ClassName,
		path = instance == game and "game" or maskedPath(instance),
		props = keyProps(instance),
	}
	local attributes, names = {}, {}
	for key in pairs(try(instance.GetAttributes, instance) or {}) do
		table.insert(names, key)
	end
	table.sort(names)
	for i = 1, math.min(#names, 40) do
		local value = sanitizeValue(instance:GetAttribute(names[i]), 0, 0, 10, 120, {}, nil)
		if value ~= nil then
			attributes[safeJsonString(names[i], 80)] = value
		end
	end
	node.attributes = attributes
	local tags = try(instance.GetTags, instance) or {}
	table.sort(tags)
	node.tags = {}
	for i = 1, math.min(#tags, 20) do
		table.insert(node.tags, safeJsonString(tags[i], 80))
	end
	local counter = { nodes = 0, cut = false }
	local total
	node.children, total = {}, #instance:GetChildren()
	if depth > 0 then
		node.children = listChildren(instance, depth, maxChildren, b, counter)
	end
	node.childCount = total
	return node, counter.cut or b.spent or (depth > 0 and total > maxChildren)
end

PROBES.module = function(args, b)
	local instance, err = resolvePath(args.path)
	if not instance then
		error(err, 0)
	end
	if instance.ClassName ~= "ModuleScript" then
		error("not a ModuleScript", 0)
	end
	local found = false
	for _, loaded in ipairs(try(getloadedmodules) or {}) do
		if loaded == instance then
			found = true
			break
		end
		if over(b) then
			break
		end
	end
	if not found then
		error("module not loaded; refusing to require", 0)
	end
	local ok, value = pcall(require, instance)
	if not ok then
		error("require failed: " .. safeJsonString(maskText(tostring(value)), 200), 0)
	end
	local snapshot =
		sanitizeValue(value, 0, clampInt(args.maxDepth, 0, 3, 2), clampInt(args.maxKeys, 1, 200, 100), 200, {}, b)
	return { path = maskedPath(instance), valueType = typeof(value), value = snapshot }, b.spent
end

PROBES.remotes = function(args, b)
	local rootInstance = game
	if type(args.path) == "string" and args.path ~= "" and args.path ~= "game" then
		local err
		rootInstance, err = resolvePath(args.path)
		if not rootInstance then
			error(err, 0)
		end
	end
	local pattern = type(args.pattern) == "string" and string.lower(string.sub(args.pattern, 1, 100)) or ""
	local max = clampInt(args.max, 1, 300, 300)
	local found, truncated = {}, false
	local function consider(candidate)
		if REMOTE_CLASSES[candidate.ClassName] then
			local path = maskedPath(candidate)
			if pattern == "" or string.find(string.lower(path), pattern, 1, true) then
				if #found >= max then
					truncated = true
					return false
				end
				table.insert(found, { path = path, className = candidate.ClassName })
			end
		end
		return true
	end
	local function scan(container)
		if not consider(container) then
			return
		end
		for _, candidate in ipairs(try(container.GetDescendants, container) or {}) do
			if over(b) then
				truncated = true
				return
			end
			if not consider(candidate) then
				return
			end
		end
	end
	if rootInstance == game then
		for _, service in ipairs(game:GetChildren()) do
			if not CORE_ROOTS[service.Name] then
				scan(service)
				if truncated then
					break
				end
			end
		end
	else
		scan(rootInstance)
	end
	table.sort(found, function(x, y)
		if x.path ~= y.path then
			return x.path < y.path
		end
		return x.className < y.className
	end)
	return { count = #found, remotes = found }, truncated
end

PROBES.refresh = function(args, b)
	local instance, err = resolvePath(args.path)
	if not instance then
		error(err, 0)
	end
	if not instance:IsA("LuaSourceContainer") then
		error("not a script", 0)
	end
	if not probeCapabilities.decompile then
		error("decompile unavailable", 0)
	end
	local hash = try(getscripthash, instance)
	local ok, source = pcall(decompile, instance)
	local failedBanner = if ok and type(source) == "string" then decompileFailureText(source) else nil
	if not ok or type(source) ~= "string" or failedBanner then
		error("decompile failed: " .. safeJsonString(maskText(tostring(failedBanner or source)), 200), 0)
	end
	local bytes = #source
	return {
		path = maskedPath(instance),
		hash = type(hash) == "string" and hash or nil,
		bytes = bytes,
		source = safeJsonString(source, REFRESH_MAX_BYTES),
		truncated = bytes > REFRESH_MAX_BYTES,
	},
		bytes > REFRESH_MAX_BYTES
end

-- FIND-BEGIN
-- Read-only search under a root by Name (case-insensitive substring), class (IsA), attribute (name, optional exact value)
-- and CollectionService tag; every given filter must match. Walks children level by level with hard caps (max results,
-- maxScan instances) and the probe budget (yields every slice), so a big Workspace never stalls a frame. A tag search
-- starts from CollectionService:GetTagged instead of walking the tree.
local FIND = { maxResults = 200, maxScan = 50000 }

function FIND.filters(args)
	local f = {}
	if type(args.name) == "string" and args.name ~= "" then
		f.name = string.lower(string.sub(args.name, 1, 100))
	end
	if type(args.className) == "string" and args.className ~= "" then
		f.className = string.sub(args.className, 1, 80)
	end
	if type(args.attribute) == "string" and args.attribute ~= "" then
		f.attribute = string.sub(args.attribute, 1, 100)
		local v = args.attributeValue
		if type(v) == "string" or type(v) == "number" or type(v) == "boolean" then
			f.hasValue = true
			f.value = v
		end
	end
	if type(args.tag) == "string" and args.tag ~= "" then
		f.tag = string.sub(args.tag, 1, 100)
	end
	if not (f.name or f.className or f.attribute or f.tag) then
		return nil
	end
	return f
end

function FIND.matches(instance, f)
	if f.className then
		local ok, isA = pcall(instance.IsA, instance, f.className)
		if not (ok and isA) then
			return false
		end
	end
	if f.name then
		local ok, name = pcall(function()
			return instance.Name
		end)
		if not ok or type(name) ~= "string" or not string.find(string.lower(name), f.name, 1, true) then
			return false
		end
	end
	if f.tag then
		local ok, has = pcall(instance.HasTag, instance, f.tag)
		if not (ok and has) then
			return false
		end
	end
	if f.attribute then
		local ok, value = pcall(instance.GetAttribute, instance, f.attribute)
		if not ok or value == nil or (f.hasValue and value ~= f.value) then
			return false
		end
	end
	return true
end

function FIND.entry(instance, f)
	local entry = { path = maskedPath(instance), className = instance.ClassName }
	if f.attribute then
		entry.value = sanitizeValue(instance:GetAttribute(f.attribute), 0, 0, 10, 120, {}, nil)
	end
	return entry
end

PROBES.find = function(args, b)
	local f = FIND.filters(args)
	if not f then
		error("find needs at least one of name, className, attribute, tag", 0)
	end
	local rootInstance = game
	if type(args.path) == "string" and args.path ~= "" and args.path ~= "game" then
		local err
		rootInstance, err = resolvePath(args.path)
		if not rootInstance then
			error(err, 0)
		end
	end
	local max = clampInt(args.max, 1, FIND.maxResults, 50)
	local maxScan = clampInt(args.maxScan, 1, FIND.maxScan, 20000)
	local found, scanned, stop = {}, 0, nil
	local function consider(instance)
		if scanned >= maxScan then
			stop = "maxScan"
			return false
		end
		scanned += 1
		if FIND.matches(instance, f) then
			if #found >= max then
				stop = "max"
				return false
			end
			table.insert(found, FIND.entry(instance, f))
		end
		return true
	end
	if f.tag then
		local CollectionService = game:GetService("CollectionService")
		for _, instance in ipairs(try(CollectionService.GetTagged, CollectionService, f.tag) or {}) do
			if over(b) then
				stop = "budget"
				break
			end
			local inside
			if rootInstance == game then
				inside = not isCore(instance)
			else
				inside = try(instance.IsDescendantOf, instance, rootInstance) == true
			end
			if inside and not consider(instance) then
				break
			end
		end
	else
		local queue, head = {}, 1
		if rootInstance == game then
			for _, service in ipairs(game:GetChildren()) do
				if not CORE_ROOTS[service.Name] and service.Name ~= "RobloxReplicatedStorage" then
					table.insert(queue, service)
				end
			end
		else
			queue = try(rootInstance.GetChildren, rootInstance) or {}
		end
		-- explicit head/tail: clearing visited slots keeps memory flat, and `#` is not reliable on a table with leading holes
		local tail = #queue
		while head <= tail do
			if over(b) then
				stop = "budget"
				break
			end
			local instance = queue[head]
			queue[head] = nil
			head += 1
			if not consider(instance) then
				break
			end
			for _, kid in ipairs(try(instance.GetChildren, instance) or {}) do
				tail += 1
				queue[tail] = kid
			end
		end
	end
	table.sort(found, function(x, y)
		if x.path ~= y.path then
			return x.path < y.path
		end
		return x.className < y.className
	end)
	return {
		root = rootInstance == game and "game" or maskedPath(rootInstance),
		count = #found,
		scanned = scanned,
		stoppedBy = stop,
		matches = found,
	},
		stop ~= nil
end
-- FIND-END

-- OUTGOING-HOOK-BEGIN
-- Opt-in client->server watch. The hook is pass-through: it records TYPES ONLY for FireServer (RemoteEvent and
-- UnreliableRemoteEvent; there is no separate FireUnreliable method) and InvokeServer (RemoteFunction), then calls
-- the original with the exact original arguments. Only the recording runs inside pcall; it never yields.
local OUTGOING = { maxRemotes = 400 }

-- Timing only (no values): per remote a fixed-size aggregate. Gaps and InvokeServer round trips go into the same 16 fixed log-scale
-- buckets (upper edges in ms, the last bucket is open-ended); keep the edges equal to TIMING_EDGES_MS in potassium_live.py.
OUTGOING.gapEdgesMs = { 1, 2, 5, 10, 20, 35, 50, 75, 100, 150, 250, 400, 600, 1000, 3000 }

function OUTGOING.bucket(ms)
	for i, edge in ipairs(OUTGOING.gapEdgesMs) do
		if ms <= edge then
			return i
		end
	end
	return #OUTGOING.gapEdgesMs + 1
end

function OUTGOING.zeros()
	return { 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 }
end

function OUTGOING.newTiming()
	-- sends/last/minGap: send count and gap stats; sec/secN/maxPerSec: sends per aligned 1 s window; starts/done/rtt: InvokeServer
	return {
		sends = 0,
		last = nil,
		minGap = nil,
		gaps = OUTGOING.zeros(),
		sec = -1,
		secN = 0,
		maxPerSec = 0,
		starts = 0,
		done = 0,
		rtt = OUTGOING.zeros(),
	}
end

-- Records one send and returns its os.clock() reading. Plain arithmetic on fixed-size state: no allocation, no yield.
function OUTGOING.timeSend(rec, method)
	local t = rec.timing
	local now = os.clock()
	t.sends += 1
	if t.last then
		local gap = math.max(0, (now - t.last) * 1000)
		if not t.minGap or gap < t.minGap then
			t.minGap = gap
		end
		local b = OUTGOING.bucket(gap)
		t.gaps[b] += 1
	end
	t.last = now
	local sec = math.floor(now)
	if sec ~= t.sec then
		t.sec = sec
		t.secN = 0
	end
	t.secN += 1
	if t.secN > t.maxPerSec then
		t.maxPerSec = t.secN
	end
	return now
end

function OUTGOING.complete(rec, t0)
	local t = rec.timing
	t.done += 1
	local b = OUTGOING.bucket(math.max(0, (os.clock() - t0) * 1000))
	t.rtt[b] += 1
end

-- Runs only when the original call returned; an error in the original propagates unchanged and stays counted as incomplete.
function OUTGOING.finish(rec, t0, ...)
	pcall(OUTGOING.complete, rec, t0)
	return ...
end

-- Returns the record and the start clock for InvokeServer (so the hook can time the round trip), nothing otherwise.
function OUTGOING.observe(ctx, self, method, ...)
	if method ~= "FireServer" and method ~= "InvokeServer" then
		return
	end
	local rec = ctx.byRemote[self]
	if not rec then
		return
	end
	if type(checkcaller) == "function" and checkcaller() then
		return
	end
	rec.count += 1
	local t0 = OUTGOING.timeSend(rec, method)
	local packed = table.pack(...)
	pcall(EVIDENCE.note, rec.ev, packed)
	if ctx.sample then
		pcall(ctx.sample, rec, packed) -- opt-in values (watch sampleValues=true); never persisted
	end
	if method == "InvokeServer" then
		return rec, t0
	end
	return nil
end

function OUTGOING.makeHook(ctx)
	return function(self, ...)
		local method = getnamecallmethod()
		if ctx.active then
			local ok, rec, t0 = pcall(OUTGOING.observe, ctx, self, method, ...)
			if type(setnamecallmethod) == "function" then
				pcall(setnamecallmethod, method)
			end
			if ok and rec and t0 then
				-- counted only now, right before the original runs, so a failure in our own bookkeeping above cannot inflate `incomplete`
				rec.timing.starts += 1
				-- not wrapped in pcall: the original's errors and yields pass through untouched
				return OUTGOING.finish(rec, t0, ctx.original(self, ...))
			end
		end
		return ctx.original(self, ...)
	end
end

function OUTGOING.newRecord()
	return { count = 0, ev = EVIDENCE.new(), timing = OUTGOING.newTiming() }
end

-- One permanent __namecall hook per game client. Restoring the previous hook after each watch would cut out any hook another
-- script installed after ours (and could crash the client), so the hook is installed once and never restored. Its state
-- lives in getgenv().__AHL_LIVE_NAMECALL, so running this agent again reuses it instead of stacking a second hook.
-- Contract (keep it when changing this block): `shared.handler` is nil while no watch records (fast path: the call goes
-- straight to `shared.original`), or a OUTGOING.makeHook closure while one does. Only the flag changes per watch.
OUTGOING.sharedKey = "__AHL_LIVE_NAMECALL"
OUTGOING.hookVersion = 1

function OUTGOING.shared()
	local shared = env[OUTGOING.sharedKey]
	if type(shared) == "table" and shared.installed == true and type(shared.original) == "function" then
		return shared
	end
	return nil
end

-- Returns the shared state and "installed" (first time) or "reused"; or nil and the reason outgoing is unavailable.
function OUTGOING.ensureHook()
	local shared = OUTGOING.shared()
	if shared then
		if shared.version ~= OUTGOING.hookVersion then
			return nil,
				"outgoing unavailable: a namecall hook from another agent version is installed (rejoin to reset)"
		end
		return shared, "reused"
	end
	if not probeCapabilities.hookmetamethod or type(newcclosure) ~= "function" then
		return nil, "outgoing: unsupported (hookmetamethod/getnamecallmethod/newcclosure missing)"
	end
	if hookBroken then
		return nil, "outgoing unavailable: installing the namecall hook failed earlier in this session"
	end
	shared = { installed = false, version = OUTGOING.hookVersion, handler = nil, original = nil }
	local original
	local hook = newcclosure(function(self, ...)
		local handler = shared.handler
		if handler == nil then
			return original(self, ...)
		end
		return handler(self, ...)
	end)
	local ok, previous = pcall(hookmetamethod, game, "__namecall", hook)
	if not ok or type(previous) ~= "function" then
		hookBroken = true
		return nil, "outgoing unsupported: hookmetamethod returned no original"
	end
	original = previous
	shared.original = previous
	shared.installed = true
	env[OUTGOING.sharedKey] = shared
	return shared, "installed"
end

-- Switches recording on for one watch: the permanent hook starts calling makeHook(ctx).
function OUTGOING.activate(shared, ctx)
	ctx.original = shared.original
	ctx.active = true
	shared.handler = OUTGOING.makeHook(ctx)
	shared.ctx = ctx
end

-- Switches recording off again (only our own ctx); with no ctx, off for everyone (agent Stop).
function OUTGOING.deactivate(ctx)
	if ctx then
		ctx.active = false
	end
	local shared = OUTGOING.shared()
	if shared and (ctx == nil or shared.ctx == ctx) then
		shared.handler = nil
		shared.ctx = nil
	end
end
-- OUTGOING-HOOK-END

-- Budgeted discovery of client-visible remotes (engine containers skipped, Workspace last). Shared by the watch sweep and
-- the passive observer. Returns found, discovered (all matches seen), truncated.
local function scanRemotes(b, includeFunctions, max)
	local found, discovered, truncated = {}, 0, false
	local function scan(container)
		for _, candidate in ipairs(try(container.GetDescendants, container) or {}) do
			if over(b) then
				truncated = true
				return
			end
			local class = candidate.ClassName
			if
				class == "RemoteEvent"
				or class == "UnreliableRemoteEvent"
				or (includeFunctions and class == "RemoteFunction")
			then
				discovered += 1
				if #found >= max then
					truncated = true
					return
				end
				table.insert(found, candidate)
			end
		end
	end
	local services = {}
	for _, service in ipairs(game:GetChildren()) do
		if not CORE_ROOTS[service.Name] and service.Name ~= "RobloxReplicatedStorage" then
			table.insert(services, service)
		end
	end
	table.sort(services, function(x, y)
		local xw, yw = x.ClassName == "Workspace", y.ClassName == "Workspace"
		if xw ~= yw then
			return yw
		end
		return x.Name < y.Name
	end)
	for _, service in ipairs(services) do
		if truncated then
			break
		end
		scan(service)
	end
	return found, discovered, truncated
end

-- OBSERVE-BEGIN
-- Passive server->client observer (Observe=true, or probe `observe {on}`). TYPES ONLY, never values; never outgoing.
-- Queue hazard: Roblox queues RemoteEvent.OnClientEvent events that arrive while the signal has no connection, and the
-- first connection drains that queue. An observer that connects first would steal the game's queued events. So we
-- connect ONLY to a remote that already has a listener that is not ours (getconnections), and disconnect again when
-- ours is the only one left. Without getconnections nothing is connected (`supported=false`).
local OBSERVE = {
	maxRemotes = 400, -- connected at the same time
	maxCandidates = 3000, -- tracked (connected or waiting for a game listener)
	flushEvery = 30, -- seconds between flush passes
	reflushAfter = 300, -- seconds before an unchanged remote gets another delta line
	tickBudget = 0.5, -- compute seconds per tick (yields every 25 remotes)
	rediscoverEvery = 600,
	maxKnown = 200, -- cumulative tags/arities remembered per remote
	maxListenerLines = 400, -- listener-state lines per flush pass (the rest follow on the next tick)
	interval = 1,
	clock = os.clock,
	active = false,
	gen = 0,
	ticking = false,
	cursor = 0,
	nextDiscover = 0,
	flushAt = 0,
	list = {},
	byInstance = {}, -- [Instance] = record | false (not an event remote)
	stats = { observed = 0, events = 0, linesWritten = 0, listenerLines = 0, droppedByCap = 0 },
}

function OBSERVE.supported()
	return type(getconnections) == "function"
end

-- Number of connections on a signal, or nil when it cannot be read.
function OBSERVE.total(signal)
	if type(getconnections) ~= "function" then
		return nil
	end
	local ok, list = pcall(getconnections, signal)
	if not ok or type(list) ~= "table" then
		return nil
	end
	return #list
end

function OBSERVE.signalOf(instance)
	local ok, signal = pcall(function()
		return instance.OnClientEvent
	end)
	if ok and signal ~= nil then
		return signal
	end
	return nil
end

function OBSERVE.ownConnections(instance)
	local rec = OBSERVE.byInstance[instance]
	if rec and rec.conn and rec.listed then
		return 1
	end
	return 0
end

-- "listening" (a connection that is not ours exists), "none" (nobody listens: connecting would steal the queue) or
-- "unavailable" (getconnections missing or failing).
function OBSERVE.check(instance)
	local signal = OBSERVE.signalOf(instance)
	local total = signal ~= nil and OBSERVE.total(signal) or nil
	if total == nil then
		return "unavailable"
	end
	if total - OBSERVE.ownConnections(instance) >= 1 then
		return "listening"
	end
	return "none"
end

function OBSERVE.guardNote(skipped, unavailable)
	if unavailable then
		return "queue guard unavailable (getconnections missing): connected without a listener check, queued events may have been consumed"
	end
	if skipped > 0 then
		return "skipped " .. tostring(skipped) .. " remote(s) with no existing listener (queue guard)"
	end
	return nil
end

function OBSERVE.register(instance)
	if OBSERVE.byInstance[instance] ~= nil then
		return
	end
	local class = try(function()
		return instance.ClassName
	end)
	if class ~= "RemoteEvent" and class ~= "UnreliableRemoteEvent" then
		OBSERVE.byInstance[instance] = false
		return
	end
	if #OBSERVE.list >= OBSERVE.maxCandidates then
		return
	end
	local stats = OBSERVE.stats
	local rec = {
		instance = instance,
		class = class,
		path = maskedPath(instance),
		ev = EVIDENCE.new(),
		known = { n = 0, set = {} },
		conn = nil,
		listed = false,
		lastLine = nil,
		dead = false,
		state = nil, -- listener state: "connected" | "no-listener" | "released" (nil = not checked yet)
		stateSent = nil, -- the state last written to the evidence stream
		stateAt = nil, -- clock of that line
		checks = 0, -- listener checks made for this remote
	}
	-- Signal handler: a counter plus the type tags, nothing else (no I/O, no yield, no decompile).
	rec.handler = function(...)
		stats.events += 1
		pcall(EVIDENCE.note, rec.ev, table.pack(...))
	end
	OBSERVE.byInstance[instance] = rec
	table.insert(OBSERVE.list, rec)
end

function OBSERVE.disconnect(rec)
	local conn = rec.conn
	if conn then
		rec.conn = nil
		rec.listed = false
		OBSERVE.stats.observed = math.max(OBSERVE.stats.observed - 1, 0)
		pcall(function()
			conn:Disconnect()
		end)
	end
end

function OBSERVE.instanceAlive(instance)
	local ok, parent = pcall(function()
		return instance.Parent
	end)
	return ok and parent ~= nil
end

function OBSERVE.tryConnect(rec)
	if rec.conn or rec.dead or OBSERVE.stats.observed >= OBSERVE.maxRemotes then
		return false
	end
	local signal = OBSERVE.signalOf(rec.instance)
	local before = signal ~= nil and OBSERVE.total(signal) or nil
	if before ~= nil then
		rec.checks += 1
	end
	if before == nil or before < 1 then
		if before ~= nil and rec.state ~= "released" then
			rec.state = "no-listener" -- checked: the game has no OnClientEvent listener
		end
		return false
	end
	local ok, conn = pcall(function()
		return signal:Connect(rec.handler)
	end)
	if not ok or conn == nil then
		return false
	end
	rec.conn = conn
	rec.state = "connected"
	OBSERVE.stats.observed += 1
	-- Some executors do not list their own connections: learn it once, so recheck counts foreign ones correctly.
	local after = OBSERVE.total(signal)
	rec.listed = after ~= nil and after > before
	return true
end

-- Disconnects when the game no longer listens (ours is the only connection left) or the remote is gone.
function OBSERVE.recheck(rec)
	if not OBSERVE.instanceAlive(rec.instance) then
		rec.dead = true
		OBSERVE.disconnect(rec)
		return
	end
	local signal = OBSERVE.signalOf(rec.instance)
	local total = signal ~= nil and OBSERVE.total(signal) or nil
	if total ~= nil then
		rec.checks += 1
	end
	if total == nil or total - (rec.listed and 1 or 0) < 1 then
		OBSERVE.disconnect(rec)
		if total ~= nil then
			rec.state = "released" -- ours became the last listener, so we let go (queue guard)
		end
	end
end

function OBSERVE.expanded(rec)
	local known, ev = rec.known, rec.ev
	if known.n >= OBSERVE.maxKnown then
		return false
	end
	for _, arity in ipairs(ev.arities) do
		if not known.set["#" .. tostring(arity)] then
			return true
		end
	end
	for index, slot in pairs(ev.slots) do
		for tag in pairs(slot.tags) do
			if not known.set[tostring(index) .. ":" .. tag] then
				return true
			end
		end
	end
	return false
end

function OBSERVE.remember(rec)
	local known, ev = rec.known, rec.ev
	local function add(key)
		if not known.set[key] and known.n < OBSERVE.maxKnown then
			known.set[key] = true
			known.n += 1
		end
	end
	for _, arity in ipairs(ev.arities) do
		add("#" .. tostring(arity))
	end
	for index, slot in pairs(ev.slots) do
		for tag in pairs(slot.tags) do
			add(tostring(index) .. ":" .. tag)
		end
	end
end

-- Writes delta lines through EVIDENCE.append (2 MB cap respected). A remote gets a line when its type info expanded
-- since its last line, or when it has unflushed counts and reflushAfter seconds passed. force = write every pending count.
function OBSERVE.flush(force)
	local stats = OBSERVE.stats
	local now = OBSERVE.clock()
	if not force and now - OBSERVE.flushAt < OBSERVE.flushEvery then
		return 0
	end
	OBSERVE.flushAt = now
	stats.lastFlush = now
	local picked, lines, masked, anyDead = {}, {}, false, false
	for _, rec in ipairs(OBSERVE.list) do
		anyDead = anyDead or rec.dead
		if rec.ev.count > 0 then
			local due = force
				or rec.dead
				or OBSERVE.expanded(rec)
				or (rec.lastLine ~= nil and now - rec.lastLine >= OBSERVE.reflushAfter)
			if due then
				if not masked then
					refreshPlayerNames()
					masked = true
				end
				local ok, line = pcall(EVIDENCE.line, rec.path, rec.class, "S->C", rec.ev)
				if ok then
					table.insert(lines, line)
					table.insert(picked, rec)
				end
			end
		end
	end
	local written = 0
	if #lines > 0 then
		local ok, count = pcall(EVIDENCE.append, lines)
		written = ok and count or 0
		for index, rec in ipairs(picked) do
			if index <= written then
				OBSERVE.remember(rec)
				rec.lastLine = now
				stats.linesWritten += 1
			else
				stats.droppedByCap += 1
			end
			rec.ev = EVIDENCE.new() -- delta semantics: the receiver sums counts and unions types
		end
	end
	if anyDead then
		local keep = {}
		for _, rec in ipairs(OBSERVE.list) do
			if rec.dead then
				OBSERVE.byInstance[rec.instance] = nil
			else
				table.insert(keep, rec)
			end
		end
		OBSERVE.list = keep
	end
	OBSERVE.flushListeners(force, now)
	return written
end

-- One listener-state line per remote whose state changed since its last line (all of them on the first flush, and again every
-- reflushAfter seconds). Same evidence stream and cap as the shape lines; bounded per pass so a big game never stalls a tick.
function OBSERVE.flushListeners(force, now)
	if OBSERVE.listenerCapped then
		-- the evidence file is full: do not rebuild and drop a batch every pass; resume once there is room again
		if EVIDENCE.bytes + 512 > EVIDENCE.capBytes then
			return 0
		end
		OBSERVE.listenerCapped = false
	end
	local picked, lines, masked = {}, {}, false
	local started = OBSERVE.clock()
	for _, rec in ipairs(OBSERVE.list) do
		if rec.state ~= nil and not rec.dead then
			local due = force
				or rec.stateSent ~= rec.state
				or rec.stateAt == nil
				or now - rec.stateAt >= OBSERVE.reflushAfter
			if due then
				if #lines >= OBSERVE.maxListenerLines or OBSERVE.clock() - started >= OBSERVE.tickBudget then
					-- continue on the next tick instead of waiting a whole flushEvery
					OBSERVE.flushAt = now - OBSERVE.flushEvery
					break
				end
				if not masked then
					refreshPlayerNames()
					masked = true
				end
				local ok, line = pcall(EVIDENCE.listenerLine, rec.path, rec.class, rec.state, rec.checks)
				if ok then
					table.insert(lines, line)
					table.insert(picked, rec)
				end
			end
		end
	end
	if #lines == 0 then
		return 0
	end
	local ok, count = pcall(EVIDENCE.append, lines)
	count = ok and count or 0
	if count < #lines then
		OBSERVE.listenerCapped = true
	end
	for index, rec in ipairs(picked) do
		if index <= count then
			rec.stateSent = rec.state
			rec.stateAt = now
			OBSERVE.stats.listenerLines += 1
		else
			OBSERVE.stats.droppedByCap += 1
		end
	end
	return count
end

function OBSERVE.status()
	local stats = OBSERVE.stats
	local pending = 0
	local states = { connected = 0, noListener = 0, released = 0, unchecked = 0 }
	for _, rec in ipairs(OBSERVE.list) do
		if not rec.conn and not rec.dead then
			pending += 1
		end
		if not rec.dead then
			if rec.state == "connected" then
				states.connected += 1
			elseif rec.state == "no-listener" then
				states.noListener += 1
			elseif rec.state == "released" then
				states.released += 1
			else
				states.unchecked += 1
			end
		end
	end
	local out = {
		listenerState = states,
		listenerCapped = OBSERVE.listenerCapped == true,
		listenerLines = stats.listenerLines,
		active = OBSERVE.active,
		supported = OBSERVE.supported(),
		observed = stats.observed,
		skippedNoListener = pending,
		events = stats.events,
		linesWritten = stats.linesWritten,
		droppedByCap = stats.droppedByCap,
		atCap = stats.observed >= OBSERVE.maxRemotes,
	}
	if stats.lastFlush then
		out.lastFlush = math.max(math.floor(OBSERVE.clock() - stats.lastFlush), 0)
	end
	if not out.supported then
		out.reason = "getconnections unavailable: nothing is connected (queue guard)"
	end
	return out
end

function OBSERVE.step()
	local gen, started = OBSERVE.gen, OBSERVE.clock()
	local function alive()
		return OBSERVE.active and OBSERVE.gen == gen and not state.stopped
	end
	local function spent()
		return OBSERVE.clock() - started >= OBSERVE.tickBudget
	end
	if not watchActive then
		if OBSERVE.discover and started >= OBSERVE.nextDiscover then
			OBSERVE.nextDiscover = started + OBSERVE.rediscoverEvery
			local found = OBSERVE.discover()
			if not alive() then
				return
			end
			for _, instance in ipairs(found or {}) do
				if OBSERVE.byInstance[instance] == nil then
					refreshPlayerNames()
					OBSERVE.register(instance)
				end
			end
		end
		local refreshed = false
		for instance in pairs(knownRemotes) do
			if OBSERVE.byInstance[instance] == nil then
				if not refreshed then
					refreshPlayerNames()
					refreshed = true
				end
				OBSERVE.register(instance)
			end
		end
		-- Connected remotes are always rechecked: a lingering connection after the game disconnected would eat events.
		local list, visited = OBSERVE.list, 0
		for _, rec in ipairs(list) do
			if rec.conn and not rec.dead then
				OBSERVE.recheck(rec)
				visited += 1
				if visited % 25 == 0 then
					task.wait()
					if not alive() then
						return
					end
				end
			end
		end
		-- Waiting remotes: round robin inside the remaining budget (a game listener may have appeared).
		local count, cursor, checked = #list, OBSERVE.cursor, 0
		while checked < count and not spent() do
			cursor = cursor % count + 1
			checked += 1
			local rec = list[cursor]
			if rec and not rec.conn and not rec.dead then
				if OBSERVE.instanceAlive(rec.instance) then
					OBSERVE.tryConnect(rec)
				else
					rec.dead = true
				end
				if checked % 25 == 0 then
					task.wait()
					if not alive() then
						return
					end
				end
			end
		end
		OBSERVE.cursor = cursor
	end
	if alive() then
		OBSERVE.flush(false)
	end
end

function OBSERVE.tick()
	if OBSERVE.ticking or not OBSERVE.active or state.stopped then
		return
	end
	OBSERVE.ticking = true
	pcall(OBSERVE.step)
	OBSERVE.ticking = false
end

function OBSERVE.setOn(on)
	if on then
		if OBSERVE.active or not OBSERVE.supported() then
			return OBSERVE.status()
		end
		local stats = OBSERVE.stats
		stats.observed, stats.events, stats.linesWritten, stats.droppedByCap, stats.lastFlush = 0, 0, 0, 0, nil
		stats.listenerLines = 0
		OBSERVE.listenerCapped = false
		OBSERVE.list, OBSERVE.byInstance = {}, {}
		OBSERVE.cursor, OBSERVE.nextDiscover = 0, 0
		OBSERVE.flushAt = OBSERVE.clock()
		OBSERVE.gen += 1
		OBSERVE.active = true
	elseif OBSERVE.active then
		pcall(OBSERVE.flush, true) -- final flush while the records still exist
		OBSERVE.active = false
		OBSERVE.gen += 1
		for _, rec in ipairs(OBSERVE.list) do
			OBSERVE.disconnect(rec)
		end
		OBSERVE.list, OBSERVE.byInstance = {}, {}
	end
	return OBSERVE.status()
end
-- OBSERVE-END

OBSERVE.discover = function()
	local found = scanRemotes(newBudget(PROBE_BUDGET), false, OBSERVE.maxCandidates)
	return found
end
observeStatusFn = OBSERVE.status

PROBES.observe = function(args)
	if args.on == true then
		OBSERVE.setOn(true)
		OBSERVE.tick()
	elseif args.on == false then
		OBSERVE.setOn(false)
	end
	return OBSERVE.status()
end

task.spawn(function()
	while not state.stopped do
		OBSERVE.tick()
		local waited = 0
		while waited < OBSERVE.interval and not state.stopped do
			task.wait(0.25)
			waited += 0.25
		end
	end
end)

if options.Observe == true then
	local status = OBSERVE.setOn(true)
	if not status.active then
		print("[AHL Live] observe: unsupported (" .. tostring(status.reason) .. ")")
	end
end

PROBES.watch = function(args, b)
	if watchActive then
		error("another watch is running", 0)
	end
	local targets = args.targets
	local sweep = targets == "all"
	if sweep then
		targets = {}
	elseif type(targets) ~= "table" or #targets == 0 then
		error("targets required", 0)
	end
	if #targets > 10 then
		error("max 10 targets", 0)
	end
	local seconds = clampInt(args.seconds, 1, sweep and 30 or 15, sweep and 10 or 5)
	local outgoing = args.outgoing == true
	-- Opt-in (default off): up to SAMPLES.max masked values per remote and direction where the default reply has none
	-- (client->server and the "*" sweep). Kept in this reply only; evidence stays types-only.
	local sampleIds = args.sampleValues == true and SAMPLES.userIds() or nil
	local function takeSample(holder, packed)
		if sampleIds then
			SAMPLES.take(holder, packed, sampleIds)
		end
	end
	local sweepMax = clampInt(args.max, 1, 400, 400)
	local discovered, sweepTruncated = 0, false
	local skippedNoListener, guardUnavailable, connectedSignals = 0, false, 0
	watchActive = true
	local conns, records, outgoingByRemote = {}, {}, {}
	local hookCtx = { active = false, byRemote = outgoingByRemote, sample = sampleIds and takeSample or nil }
	local outgoingHook = "none"
	local outgoingNote
	local outgoingCount = 0
	local function trackOutgoing(record, instance)
		if outgoing and not outgoingByRemote[instance] and outgoingCount < OUTGOING.maxRemotes then
			record.outgoing = OUTGOING.newRecord()
			if sampleIds then
				record.outgoing.values = {}
			end
			outgoingByRemote[instance] = record.outgoing
			outgoingCount += 1
		end
	end
	local ok, failure = pcall(function()
		if sweep then
			-- Budgeted discovery of every client-visible remote event (engine containers skipped, Workspace last).
			local found
			found, discovered, sweepTruncated = scanRemotes(b, outgoing, sweepMax)
			for _, instance in ipairs(found) do
				-- Queue guard: connect only where the game already listens (see OBSERVE).
				local isEvent = instance.ClassName ~= "RemoteFunction"
				local verdict = isEvent and OBSERVE.check(instance) or "listening"
				if verdict == "none" then
					skippedNoListener += 1
				elseif verdict == "unavailable" then
					guardUnavailable = true
				end
				if verdict ~= "none" or outgoing or isEvent then
					local record = newRecord()
					record.kind = "event"
					record.values = sampleIds and {} or nil
					record.path = maskedPath(instance)
					record.className = instance.ClassName
					if isEvent and verdict ~= "unavailable" then
						record.listener = verdict == "none" and "no-listener" or "connected"
					end
					table.insert(records, record)
					if isEvent and verdict ~= "none" then
						connectedSignals += 1
						table.insert(
							conns,
							instance.OnClientEvent:Connect(function(...)
								record.count += 1
								local packed = table.pack(...)
								pcall(EVIDENCE.note, record.ev, packed)
								if sampleIds then
									pcall(takeSample, record, packed)
								end
							end)
						)
					end
					trackOutgoing(record, instance)
				end
			end
		end
		for _, target in ipairs(targets) do
			local record = newRecord()
			record.kind = type(target) == "table" and tostring(target.kind) or "?"
			table.insert(records, record)
			local instance, err
			if type(target) == "table" then
				instance, err = resolvePath(target.path)
			else
				err = "target must be an object"
			end
			if not instance then
				record.path = type(target) == "table" and safeJsonString(maskText(tostring(target.path)), 200) or "?"
				record.error = err
				continue
			end
			record.path = maskedPath(instance)
			record.className = instance.ClassName
			local function onCall(...)
				pcall(recordCall, record, table.pack(...))
			end
			if target.kind == "event" then
				local signal
				if instance:IsA("RemoteEvent") or instance:IsA("UnreliableRemoteEvent") then
					signal = instance.OnClientEvent
					trackOutgoing(record, instance)
					local verdict = OBSERVE.check(instance)
					if verdict == "listening" then
						record.listener = "connected"
					end
					if verdict == "none" then
						signal = nil
						skippedNoListener += 1
						record.listener = "no-listener"
						record.skipped = true
						record.note = "skipped: no existing listener on OnClientEvent (queue guard)"
					elseif verdict == "unavailable" then
						guardUnavailable = true
					end
				elseif outgoing and instance:IsA("RemoteFunction") then
					trackOutgoing(record, instance)
				elseif instance:IsA("BindableEvent") then
					signal = instance.Event
				end
				if signal then
					table.insert(conns, signal:Connect(onCall))
				elseif record.skipped then
					-- queue guard: nothing connected, the note says why
				elseif not record.outgoing then
					record.error = "not an event instance"
				elseif instance:IsA("RemoteFunction") then
					record.note = "RemoteFunction: only outgoing InvokeServer is observed"
				else
					record.error = "not an event instance"
				end
			elseif target.kind == "attribute" then
				if type(target.name) ~= "string" or target.name == "" then
					record.error = "attribute name required"
				else
					record.name = safeJsonString(target.name, 80)
					table.insert(
						conns,
						instance:GetAttributeChangedSignal(target.name):Connect(function()
							onCall(instance:GetAttribute(target.name))
						end)
					)
				end
			elseif target.kind == "value" then
				if instance:IsA("ValueBase") then
					table.insert(conns, instance.Changed:Connect(onCall))
				else
					record.error = "not a ValueBase"
				end
			else
				record.error = "unknown target kind"
			end
		end
		if next(outgoingByRemote) ~= nil then
			local shared, how = OUTGOING.ensureHook()
			if shared then
				OUTGOING.activate(shared, hookCtx)
				outgoingHook = how
			else
				outgoingNote = how
			end
		end
		local untilClock = os.clock() + seconds
		while os.clock() < untilClock and not state.stopped do
			task.wait(0.1)
		end
	end)
	-- From here the permanent hook only passes calls through (fast path). It is never restored, see OUTGOING.ensureHook.
	pcall(OUTGOING.deactivate, hookCtx)
	for _, connection in ipairs(conns) do
		pcall(function()
			connection:Disconnect()
		end)
	end
	if outgoingHook ~= "none" then
		outgoingNote = outgoingNote
			or ("namecall hook " .. outgoingHook .. "; it stays installed and idle between watches (never restored)")
	end
	watchActive = false
	if not ok then
		error(safeJsonString(maskText(tostring(failure)), 300), 0)
	end
	local evidenceLines = EVIDENCE.flush(records)
	if sweep then
		local rows = {}
		for _, record in ipairs(records) do
			local outCount = record.outgoing and record.outgoing.count or 0
			if record.count > 0 or outCount > 0 then
				local arities = table.clone(record.ev.arities)
				table.sort(arities)
				local row = {
					path = record.path,
					className = record.className,
					count = record.count,
					arities = arities,
					types = EVIDENCE.types(record.ev),
				}
				if record.values and #record.values > 0 then
					row.values = record.values
				end
				if outCount > 0 then
					row.outgoing = { count = outCount, types = EVIDENCE.types(record.outgoing.ev) }
					if record.outgoing.values and #record.outgoing.values > 0 then
						row.outgoing.values = record.outgoing.values
					end
				end
				table.insert(rows, row)
			end
		end
		table.sort(rows, function(x, y)
			if x.count ~= y.count then
				return x.count > y.count
			end
			return x.path < y.path
		end)
		local valuesDropped = sampleIds ~= nil and SAMPLES.trim(rows, 40, 400 * 1024) or nil
		return {
			seconds = seconds,
			discovered = discovered,
			connected = connectedSignals,
			skippedNoListener = skippedNoListener,
			note = OBSERVE.guardNote(skippedNoListener, guardUnavailable),
			truncated = sweepTruncated,
			sampleValues = sampleIds ~= nil,
			valuesDropped = valuesDropped,
			evidenceLines = evidenceLines,
			outgoingHook = outgoingHook,
			outgoingNote = outgoingNote,
			targets = rows,
		},
			sweepTruncated
	end
	for _, record in ipairs(records) do
		record.ev = nil
		local out = record.outgoing
		if out then
			local arities = table.clone(out.ev.arities)
			table.sort(arities)
			record.outgoing =
				{ count = out.count, arities = arities, types = EVIDENCE.types(out.ev), values = out.values }
		end
	end
	local valuesDropped = sampleIds ~= nil and SAMPLES.trim(records, 10, 400 * 1024) or nil
	return {
		seconds = seconds,
		sampleValues = sampleIds ~= nil,
		valuesDropped = valuesDropped,
		outgoingHook = outgoingHook,
		outgoingNote = outgoingNote,
		skippedNoListener = skippedNoListener,
		note = OBSERVE.guardNote(skippedNoListener, guardUnavailable),
		evidenceLines = evidenceLines,
		targets = records,
	},
		false
end

local function runProbe(id, request)
	local started = os.clock()
	local response = { id = id, ok = false, elapsedMs = 0, truncated = false }
	local kind = type(request) == "table" and request.kind or nil
	local handler = type(kind) == "string" and PROBES[kind] or nil
	if not handler then
		response.error = "unknown probe kind: " .. safeJsonString(tostring(kind), 40)
	else
		local args = type(request.args) == "table" and request.args or {}
		refreshPlayerNames()
		local b = newBudget(PROBE_BUDGET)
		local ok, result, truncated = pcall(handler, args, b)
		if ok then
			response.ok = true
			response.result = result
			response.truncated = truncated == true or b.spent
		else
			response.error = safeJsonString(maskText(tostring(result)), 300)
		end
	end
	response.elapsedMs = math.floor((os.clock() - started) * 1000)
	local encodedOk, encoded = pcall(HttpService.JSONEncode, HttpService, response)
	if not encodedOk or #encoded > MAX_RESPONSE_BYTES then
		encoded = HttpService:JSONEncode({
			id = id,
			ok = false,
			error = "response not encodable or too large",
			elapsedMs = response.elapsedMs,
			truncated = false,
		})
	end
	pcall(writefile, PROBE_DIR .. "/res-" .. id .. ".json", encoded)
end

local function writeHeartbeat(seq)
	pcall(
		writefile,
		PROBE_DIR .. "/agent.json",
		HttpService:JSONEncode({
			placeId = safeJsonNumber(game.PlaceId),
			gameId = safeJsonNumber(game.GameId),
			seq = seq,
			probeVersion = PROBE_VERSION,
			enabled = probesEnabled,
			reason = probeReason,
			capabilities = probeCapabilities,
			observe = OBSERVE.status(),
		})
	)
end

local function probeShutdown()
	if probeCapabilities.delfile then
		pcall(delfile, PROBE_DIR .. "/agent.json")
	end
end

task.spawn(function()
	local seq = 0
	while not state.stopped do
		seq += 1
		writeHeartbeat(seq)
		local waited = 0
		while waited < 2 and not state.stopped do
			task.wait(0.25)
			waited += 0.25
		end
	end
end)

if probesEnabled then
	task.spawn(function()
		-- Leftovers from an earlier run would be answered with stale intent: clear them.
		for _, file in ipairs(try(listfiles, PROBE_DIR) or {}) do
			local name = string.match(tostring(file), "([^/\\]+)$") or ""
			if string.match(name, "^req%-") or string.match(name, "^res%-") then
				pcall(delfile, file)
			end
		end
		local handled, failures = {}, {}
		while not state.stopped do
			local present = {}
			for _, file in ipairs(try(listfiles, PROBE_DIR) or {}) do
				local name = string.match(tostring(file), "([^/\\]+)$") or ""
				local id = string.match(name, "^req%-([%w_%-]+)%.json$")
				if id and #id <= 64 then
					present[id] = true
					if not handled[id] then
						local readOk, text = pcall(readfile, file)
						local decodeOk, request = false, nil
						if readOk and type(text) == "string" then
							decodeOk, request = pcall(HttpService.JSONDecode, HttpService, text)
						end
						failures[id] = (failures[id] or 0) + 1
						if decodeOk or failures[id] > 5 then
							handled[id] = true
							if not pcall(delfile, file) then
								handled[id] = true -- never answer the same file twice even if it cannot be removed
							end
							task.spawn(runProbe, id, decodeOk and request or nil)
						end
					end
				end
			end
			for id in pairs(handled) do
				if not present[id] then
					handled[id] = nil
					failures[id] = nil
				end
			end
			task.wait(0.25)
		end
	end)
end

local api = {}
function api.Stop()
	pcall(OUTGOING.deactivate, nil) -- the permanent namecall hook goes back to pure pass-through; it is not removed
	pcall(OBSERVE.setOn, false) -- final evidence flush + disconnect before the agent goes quiet
	state.stopped = true
	probeShutdown()
	if teleportQueue then
		-- Best effort: an empty queue call asks the executor to drop the queued resume (support varies by executor).
		pcall(teleportQueue, "")
	end
	teleportArmed = false
	probeCapabilities.persistTeleport = false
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
	local stats = writeStatus()
	stats.observe = OBSERVE.status()
	return stats
end
api.Root = root
api.Probes = { enabled = probesEnabled, reason = probeReason, dir = PROBE_DIR }
env.__AHL_LIVE = api
print(
	"[AHL Live] streaming to workspace/"
		.. root
		.. " (probes: "
		.. probeReason
		.. ", teleport: "
		.. (teleportArmed and "armed" or teleportReason)
		.. ")"
)
return api
