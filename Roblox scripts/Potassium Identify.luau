--!nocheck
-- Potassium Identify: read-only triage scan. Never requires modules, fires remotes, hooks or edits instances.
-- Overrides: getgenv().__AHL_IDENTIFY_OPTIONS = {MaxSeconds=20, WriteJson=true, IncludeCore=false}
local env = getfenv()
if type(getgenv) == "function" then
	local ok, e = pcall(getgenv)
	if ok and type(e) == "table" then
		env = e
	end
end
local options = env.__AHL_IDENTIFY_OPTIONS
if type(options) ~= "table" then
	options = {}
end
local MAX_SECONDS = type(options.MaxSeconds) == "number" and options.MaxSeconds or 20
local WRITE_JSON = options.WriteJson ~= false
local INCLUDE_CORE = options.IncludeCore == true
print("[Potassium Identify] scanning… (results in ~10 s; see F9 console)")

local api = {
	writefile = writefile,
	getnilinstances = getnilinstances,
	getscriptbytecode = getscriptbytecode,
	gethiddenproperty = gethiddenproperty,
	rconsoleprint = rconsoleprint,
}
local function available(value)
	return type(value) == "function"
end
local HttpService = game:GetService("HttpService")
local startClock = os.clock()

local function property(instance, name)
	local ok, value = pcall(function()
		return instance[name]
	end)
	if ok and value ~= nil then
		return value
	end
	if available(api.gethiddenproperty) then
		ok, value = pcall(api.gethiddenproperty, instance, name)
		if ok then
			return value
		end
	end
	return nil
end

-- Paths never expose account names: Players.<name> is rewritten.
local function fullName(instance)
	local ok, name = pcall(instance.GetFullName, instance)
	local text = ok and name or tostring(property(instance, "Name") or "unnamed")
	text = text:gsub("^Players%.[^%.]+", "Players.<Account>")
	return text
end

local function validUtf8(value)
	local ok, length = pcall(utf8.len, value)
	return ok and length ~= nil
end
local function safeJsonString(value, maxBytes)
	local text = tostring(value or "")
	if maxBytes and #text > maxBytes then
		local cut = maxBytes - 3
		if cut < 1 then
			cut = 1
		end
		while cut > 0 and not validUtf8(text:sub(1, cut)) do
			cut -= 1
		end
		text = text:sub(1, cut) .. "..."
	end
	if not validUtf8(text) then
		text = text:gsub("[^\32-\126\r\n\t]", "?")
	end
	return text
end
local function safeJsonNumber(value)
	if type(value) ~= "number" then
		return nil
	end
	if value ~= value or value == math.huge or value == -math.huge then
		return tostring(value)
	end
	return value
end
local function sanitizeForJson(value, depth, seenTables)
	local kind = type(value)
	if kind == "nil" or kind == "boolean" then
		return value
	elseif kind == "number" then
		return safeJsonNumber(value)
	elseif kind == "string" then
		return safeJsonString(value)
	elseif kind ~= "table" then
		return safeJsonString(typeof(value))
	end
	local currentDepth = depth or 0
	if currentDepth > 12 then
		return "<max-depth>"
	end
	local seen = seenTables or {}
	if seen[value] then
		return "<cycle>"
	end
	seen[value] = true
	local count, maxInt, isArray = 0, 0, true
	for k in pairs(value) do
		count += 1
		if type(k) == "number" and k >= 1 and math.floor(k) == k then
			if k > maxInt then
				maxInt = k
			end
		else
			isArray = false
		end
	end
	local out = {}
	if isArray and count == maxInt then
		for i = 1, count do
			local cleaned = sanitizeForJson(value[i], currentDepth + 1, seen)
			table.insert(out, if cleaned == nil then "" else cleaned)
		end
	else
		for k, v in pairs(value) do
			local cleaned = sanitizeForJson(v, currentDepth + 1, seen)
			if cleaned ~= nil then
				out[safeJsonString(k)] = cleaned
			end
		end
	end
	seen[value] = nil
	return out
end

-- Yield pacing: small frames (every 200 items or 1/60 s), overall cap MAX_SECONDS.
local lastYield, tickCount, partial = os.clock(), 0, false
local function pace()
	tickCount += 1
	local now = os.clock()
	if tickCount % 200 == 0 or now - lastYield > 1 / 60 then
		task.wait()
		lastYield = os.clock()
	end
	if os.clock() - startClock > MAX_SECONDS then
		partial = true
	end
	return partial
end

-- Roblox-owned roots by reference (same approach as the exporter).
local systemRoots = {}
if not INCLUDE_CORE then
	local ok, core = pcall(game.GetService, game, "CorePackages")
	if ok and property(core, "ClassName") == "CorePackages" then
		table.insert(systemRoots, core)
	end
	local found, gui = pcall(game.GetService, game, "CoreGui")
	if found and property(gui, "ClassName") == "CoreGui" then
		local listed, children = pcall(gui.GetChildren, gui)
		if listed and type(children) == "table" then
			local names = { RobloxGui = true, RobloxPromptGui = true, RobloxLoadingGui = true }
			for _, child in ipairs(children) do
				if names[property(child, "Name")] then
					table.insert(systemRoots, child)
				end
			end
		end
	end
end
local rootSet, systemMemo = {}, {}
for _, root in ipairs(systemRoots) do
	rootSet[root] = true
end
local function systemInstance(instance)
	local chain, visited, current = {}, {}, instance
	while current and current ~= game and systemMemo[current] == nil and not rootSet[current] do
		if visited[current] then
			return false
		end
		visited[current] = true
		table.insert(chain, current)
		current = property(current, "Parent")
	end
	local excluded = current ~= nil and (rootSet[current] == true or systemMemo[current] == true)
	for _, object in ipairs(chain) do
		systemMemo[object] = excluded
	end
	return excluded
end

local scriptClasses = { Script = true, LocalScript = true, ModuleScript = true }
local remoteClasses = { RemoteEvent = true, UnreliableRemoteEvent = true, RemoteFunction = true }

-- Framework rules: a rule is a list of markers that must all occur in ONE script's bytecode.
-- rules: strong (each alone proves the framework). weakRules: generic names, counted only in
-- scripts that also contain a strong marker; otherwise recorded as weakIgnored.
local FRAMEWORKS = {
	{
		name = "Knit",
		rules = { { "KnitStart" }, { "KnitInit" } },
		weakRules = { { "GetController" }, { "CreateService" }, { "CreateController" } },
		indexPrefix = "sleitnick_knit@",
		moduleNames = { knit = true },
	},
	{
		name = "Comm",
		rules = { { "ClientComm" }, { "ServerComm" } },
		weakRules = { { "GetFunction", "BuildObject" } },
		indexPrefix = "sleitnick_comm@",
		moduleNames = { comm = true },
	},
	{
		name = "ByteNet",
		rules = { { "definePacket" }, { "defineNamespace" } },
		remoteNames = { "ByteNetReliable", "ByteNetUnreliable" },
		moduleNames = { bytenet = true },
	},
	{
		name = "Zap",
		rules = { { "ZAP_RELIABLE" }, { "ZAP_UNRELIABLE" } },
		remoteNames = { "ZAP_RELIABLE", "ZAP_UNRELIABLE" },
		moduleNames = { zap = true },
	},
	{
		name = "Blink",
		rules = { { "BLINK_RELIABLE" }, { "BLINK_UNRELIABLE" } },
		remoteNames = { "BLINK_RELIABLE", "BLINK_UNRELIABLE" },
		moduleNames = { blink = true },
	},
	{
		name = "BridgeNet2",
		rules = { { "ReferenceBridge" }, { "ServerBridge" }, { "ClientBridge" } },
		indexPrefix = "ffrostflame_bridgenet2@",
		moduleNames = { bridgenet2 = true, bridgenet = true },
	},
	{
		name = "Red",
		rules = {},
		indexPrefix = "red-blox_red@",
		moduleNames = { red = true },
	},
}
local OBF_MARKERS = { "LPH_", "Luraph", "MoonSec", "IronBrew", "Prometheus", "PSU_" }
local markerSet, markerList = {}, {}
local function addMarker(m)
	if not markerSet[m] then
		markerSet[m] = true
		table.insert(markerList, m)
	end
end
for _, fw in ipairs(FRAMEWORKS) do
	for _, rule in ipairs(fw.rules) do
		for _, m in ipairs(rule) do
			addMarker(m)
		end
	end
end
for _, fw in ipairs(FRAMEWORKS) do
	for _, rule in ipairs(fw.weakRules or {}) do
		for _, m in ipairs(rule) do
			addMarker(m)
		end
	end
end
for _, m in ipairs(OBF_MARKERS) do
	addMarker(m)
end
for _, m in ipairs({ "buffer", "writeu8", "readu8", "bxor", "char" }) do
	addMarker(m)
end

local state = {}
for _, fw in ipairs(FRAMEWORKS) do
	state[fw.name] = {
		fw = fw,
		markers = {},
		samples = {},
		remotes = {},
		index = {},
		structure = {},
		nameOnly = {},
		weakIgnored = {},
	}
end
local function sample(list, instance)
	if #list < 5 then
		table.insert(list, instance)
	end
end

-- Sweep
local scripts, remoteCounts, remoteTotal = {}, { RemoteEvent = 0, UnreliableRemoteEvent = 0, RemoteFunction = 0 }, 0
local remoteParents, indexPackages, indexSeen = {}, {}, {}
local excludedScripts, seen = 0, {}
local knitStructure, knitStructureSamples = 0, {}

local function packageEvidence(indexFolder)
	local listed, children = pcall(indexFolder.GetChildren, indexFolder)
	if not (listed and type(children) == "table") then
		return
	end
	for _, child in ipairs(children) do
		local name = tostring(property(child, "Name") or "")
		local lower = name:lower()
		if not indexSeen[name] then
			indexSeen[name] = true
			table.insert(indexPackages, name)
		end
		for _, fw in ipairs(FRAMEWORKS) do
			if fw.indexPrefix and lower:sub(1, #fw.indexPrefix) == fw.indexPrefix then
				table.insert(state[fw.name].index, safeJsonString(name, 80))
			end
		end
	end
end

local function consider(instance)
	if seen[instance] then
		return
	end
	seen[instance] = true
	local class = property(instance, "ClassName")
	local isScript, isRemote = scriptClasses[class], remoteClasses[class]
	local name = property(instance, "Name")
	local isIndex = name == "_Index"
	if not (isScript or isRemote or isIndex) then
		return
	end
	if systemInstance(instance) then
		if isScript then
			excludedScripts += 1
		end
		return
	end
	if isIndex then
		packageEvidence(instance)
	elseif isScript then
		if class == "Script" then
			local context = property(instance, "RunContext")
			local value = type(context) == "number" and context or (context and property(context, "Value"))
			if value ~= 2 then
				return
			end
		end
		table.insert(scripts, instance)
		local lower = tostring(name):lower()
		for _, fw in ipairs(FRAMEWORKS) do
			if fw.moduleNames[lower] then
				sample(state[fw.name].nameOnly, instance)
			end
		end
	else
		remoteCounts[class] += 1
		remoteTotal += 1
		local parent = property(instance, "Parent")
		if parent then
			remoteParents[parent] = (remoteParents[parent] or 0) + 1
			local pname = property(parent, "Name")
			if pname == "RE" or pname == "RF" or pname == "RP" then
				local service = property(parent, "Parent")
				local services = service and property(service, "Parent")
				if services and property(services, "Name") == "Services" then
					knitStructure += 1
					sample(knitStructureSamples, instance)
				end
			end
		end
		local text = tostring(name)
		for _, fw in ipairs(FRAMEWORKS) do
			for _, rn in ipairs(fw.remoteNames or {}) do
				if text:find(rn, 1, true) then
					sample(state[fw.name].remotes, instance)
				end
			end
		end
	end
end

local okDesc, descendants = pcall(game.GetDescendants, game)
if not okDesc or type(descendants) ~= "table" then
	descendants = {}
end
for _, instance in ipairs(descendants) do
	consider(instance)
	if pace() then
		break
	end
end
local nilSwept = false
if not partial and available(api.getnilinstances) then
	local listed, values = pcall(api.getnilinstances)
	if listed and type(values) == "table" then
		nilSwept = true
		for _, instance in ipairs(values) do
			if instance ~= game then
				consider(instance)
				local gotChildren, children = pcall(instance.GetDescendants, instance)
				if gotChildren and type(children) == "table" then
					for _, child in ipairs(children) do
						consider(child)
						if pace() then
							break
						end
					end
				end
			end
			if pace() then
				break
			end
		end
	end
end

-- Bytecode analysis
local bytecodeApi = available(api.getscriptbytecode)
local totalBytes, bytecodeCount = 0, 0
local sized = {}
local obfCounts, obfScripts, obfSamples = {}, 0, {}
local suspect, suspectSamples = 0, {}
local bufferScripts = 0
if bytecodeApi then
	for _, instance in ipairs(scripts) do
		if partial then
			break
		end
		local fetched, bc = pcall(api.getscriptbytecode, instance)
		if fetched and type(bc) == "string" and #bc > 0 then
			local size = #bc
			bytecodeCount += 1
			totalBytes += size
			table.insert(sized, { size = size, instance = instance })
			local hit = {}
			for _, m in ipairs(markerList) do
				if string.find(bc, m, 1, true) then
					hit[m] = true
				end
			end
			for _, fw in ipairs(FRAMEWORKS) do
				local st = state[fw.name]
				local strongHit = false
				for _, rule in ipairs(fw.rules) do
					local all = true
					for _, m in ipairs(rule) do
						if not hit[m] then
							all = false
							break
						end
					end
					if all then
						strongHit = true
						local key = table.concat(rule, "+")
						st.markers[key] = (st.markers[key] or 0) + 1
						sample(st.samples, instance)
					end
				end
				for _, rule in ipairs(fw.weakRules or {}) do
					local all = true
					for _, m in ipairs(rule) do
						if not hit[m] then
							all = false
							break
						end
					end
					if all then
						local key = table.concat(rule, "+")
						if strongHit then
							st.markers[key] = (st.markers[key] or 0) + 1
							sample(st.samples, instance)
						else
							st.weakIgnored[key] = (st.weakIgnored[key] or 0) + 1
						end
					end
				end
			end
			local obfHit = false
			for _, m in ipairs(OBF_MARKERS) do
				if hit[m] then
					obfHit = true
					obfCounts[m] = (obfCounts[m] or 0) + 1
				end
			end
			if obfHit then
				obfScripts += 1
				sample(obfSamples, instance)
			end
			if size >= 65536 and hit.bxor and hit.char then
				suspect += 1
				if #suspectSamples < 5 then
					table.insert(suspectSamples, { size = size, instance = instance })
				end
			end
			if hit.buffer and (hit.writeu8 or hit.readu8) then
				bufferScripts += 1
			end
		end
		pace()
	end
end

-- Reduce
local detected = {}
local frameworkReport = {}
for _, fw in ipairs(FRAMEWORKS) do
	local st = state[fw.name]
	local code = next(st.markers) ~= nil
	local structure = #st.index > 0 or #st.remotes > 0 or (fw.name == "Knit" and knitStructure > 0)
	local isDetected = code or structure
	if isDetected then
		table.insert(detected, fw.name)
	end
	local paths = {}
	for _, inst in ipairs(st.samples) do
		table.insert(paths, fullName(inst))
	end
	local remoteSamples = {}
	for _, inst in ipairs(st.remotes) do
		table.insert(remoteSamples, fullName(inst))
	end
	local nameOnly = {}
	if not isDetected then
		for _, inst in ipairs(st.nameOnly) do
			table.insert(nameOnly, fullName(inst) .. " (name-only, ignored)")
		end
	end
	local evidence = { markers = st.markers, scriptSamples = paths, remoteSamples = remoteSamples, index = st.index }
	if next(st.weakIgnored) ~= nil then
		evidence.weakIgnored = st.weakIgnored
	end
	if fw.name == "Knit" then
		evidence.serviceRemoteStructure = knitStructure
		local ks = {}
		for _, inst in ipairs(knitStructureSamples) do
			table.insert(ks, fullName(inst))
		end
		evidence.serviceRemoteSamples = ks
	end
	if #nameOnly > 0 then
		evidence.nameOnly = nameOnly
	end
	frameworkReport[fw.name] = { detected = isDetected, evidence = evidence }
end
local bufferMux = remoteTotal <= 12 and bufferScripts >= 2
table.sort(indexPackages)
local packageList = {}
for i = 1, math.min(30, #indexPackages) do
	packageList[i] = safeJsonString(indexPackages[i], 80)
end
table.sort(sized, function(a, b)
	return a.size > b.size
end)
local topScripts, bigScripts = {}, 0
for _, entry in ipairs(sized) do
	if entry.size >= 1048576 then
		bigScripts += 1
	end
end
for i = 1, math.min(5, #sized) do
	table.insert(topScripts, { path = fullName(sized[i].instance), kb = math.floor(sized[i].size / 102.4) / 10 })
end
local obfPaths = {}
for _, inst in ipairs(obfSamples) do
	table.insert(obfPaths, fullName(inst))
end
local suspectPaths = {}
for _, entry in ipairs(suspectSamples) do
	table.insert(suspectPaths, { path = fullName(entry.instance), kb = math.floor(entry.size / 102.4) / 10 })
end
local parentList, parentCount = {}, 0
for parent, count in pairs(remoteParents) do
	parentCount += 1
	table.insert(parentList, { parent = parent, count = count })
end
table.sort(parentList, function(a, b)
	return a.count > b.count
end)
local function classOf(instance)
	return tostring(property(instance, "ClassName") or "?")
end
-- Nearest ModuleScript at the parent itself or within 2 ancestor levels.
local function moduleOwner(instance)
	local current = instance
	for _ = 0, 2 do
		if current == nil or current == game then
			break
		end
		if classOf(current) == "ModuleScript" then
			return current
		end
		current = property(current, "Parent")
	end
	return nil
end
local topParents = {}
for i = 1, math.min(5, #parentList) do
	table.insert(topParents, {
		path = fullName(parentList[i].parent),
		class = classOf(parentList[i].parent),
		count = parentList[i].count,
	})
end
local moduleOwnedRemoteParents = {}
for _, entry in ipairs(parentList) do
	if #moduleOwnedRemoteParents >= 5 or entry.count < 20 then
		break
	end
	if moduleOwner(entry.parent) ~= nil then
		table.insert(moduleOwnedRemoteParents, {
			path = fullName(entry.parent),
			class = classOf(entry.parent),
			count = entry.count,
		})
	end
end

local reasons = {}
if #detected > 0 then
	table.insert(reasons, "framework evidence: " .. table.concat(detected, ", "))
end
if bufferMux then
	table.insert(reasons, "buffer multiplexer (" .. remoteTotal .. " remotes, " .. bufferScripts .. " buffer scripts)")
end
if #moduleOwnedRemoteParents > 0 then
	local top = moduleOwnedRemoteParents[1]
	table.insert(reasons, "module-owned remote registry (" .. top.path .. ": " .. top.count .. ")")
end
if obfScripts > 0 or suspect > 0 then
	table.insert(reasons, ("obfuscation (%d marked, %d suspect)"):format(obfScripts, suspect))
end
if bigScripts > 0 then
	table.insert(reasons, bigScripts .. " script(s) >= 1 MB")
end
local verdict = #reasons > 0 and ("EXPORT RECOMMENDED: " .. table.concat(reasons, "; "))
	or "Plain direct remotes - low value for analyzer testing"

local scanSeconds = math.floor((os.clock() - startClock) * 100) / 100
local result = {
	placeId = game.PlaceId,
	gameId = game.GameId,
	scanSeconds = scanSeconds,
	partial = partial,
	apisAvailable = {
		getscriptbytecode = bytecodeApi,
		getnilinstances = available(api.getnilinstances),
		nilSwept = nilSwept,
		writefile = available(api.writefile),
	},
	evidenceMode = bytecodeApi and "bytecode+tree" or "instance-tree-only",
	scripts = {
		total = #scripts,
		withBytecode = bytecodeCount,
		excludedSystem = excludedScripts,
		totalBytecodeBytes = totalBytes,
		top = topScripts,
		over1MB = bigScripts,
	},
	remotes = {
		total = remoteTotal,
		byClass = remoteCounts,
		distinctParents = parentCount,
		topParents = topParents,
		moduleOwnedRemoteParents = moduleOwnedRemoteParents,
	},
	frameworks = frameworkReport,
	bufferMultiplexer = { detected = bufferMux, bufferScripts = bufferScripts },
	indexPackages = packageList,
	obfuscation = {
		markedScripts = obfScripts,
		markers = obfCounts,
		markedSamples = obfPaths,
		suspectHeuristic = suspect,
		suspectSamples = suspectPaths,
	},
	verdict = verdict,
}

local reportLines = {}
local function say(text)
	local line = "[Potassium Identify] " .. text
	print(line)
	table.insert(reportLines, line)
end
say(
	("place %s | scripts %d (bytecode %d, excl system %d) | %.1f MB | %.1fs%s"):format(
		tostring(game.PlaceId),
		#scripts,
		bytecodeCount,
		excludedScripts,
		totalBytes / 1048576,
		scanSeconds,
		partial and " | PARTIAL" or ""
	)
)
if not bytecodeApi then
	say("getscriptbytecode unavailable: instance-tree evidence only (no code markers, no size/obfuscation data)")
end
say(
	("remotes %d (RE %d, URE %d, RF %d) in %d parents"):format(
		remoteTotal,
		remoteCounts.RemoteEvent,
		remoteCounts.UnreliableRemoteEvent,
		remoteCounts.RemoteFunction,
		parentCount
	)
)
for _, p in ipairs(topParents) do
	say(("  parent %s [%s]: %d"):format(p.path, p.class, p.count))
end
for _, p in ipairs(moduleOwnedRemoteParents) do
	say(("  module-owned remotes: %s (%d) \226\128\148 dispatcher/proxy registry candidate"):format(p.path, p.count))
end
say("frameworks: " .. (#detected > 0 and table.concat(detected, ", ") or "none evidenced"))
for _, fw in ipairs(FRAMEWORKS) do
	local ev = frameworkReport[fw.name].evidence
	if ev.nameOnly then
		say("  " .. fw.name .. ": " .. ev.nameOnly[1])
	end
	if ev.weakIgnored and not frameworkReport[fw.name].detected then
		local parts = {}
		for k, v in pairs(ev.weakIgnored) do
			table.insert(parts, k .. " x" .. v)
		end
		table.sort(parts)
		say("  " .. fw.name .. ": weak markers only (" .. table.concat(parts, ", ") .. "), ignored")
	end
end
say("buffer multiplexer: " .. tostring(bufferMux) .. " (buffer scripts " .. bufferScripts .. ")")
if #packageList > 0 then
	say(("_Index packages (%d): %s"):format(#indexPackages, table.concat(packageList, ", ")):sub(1, 300))
end
local obfNames = {}
for k, v in pairs(obfCounts) do
	table.insert(obfNames, k .. "=" .. v)
end
table.sort(obfNames)
say(("obfuscation: %d marked [%s], %d suspect (heuristic)"):format(obfScripts, table.concat(obfNames, " "), suspect))
for _, p in ipairs(obfPaths) do
	say("  marked " .. p)
end
for _, entry in ipairs(suspectPaths) do
	say(("  suspect %s (%.1f KB)"):format(entry.path, entry.kb))
end
for _, entry in ipairs(topScripts) do
	say(("  big %s %.1f KB"):format(entry.path, entry.kb))
end
say(verdict)

local wroteFile = nil
if WRITE_JSON and available(api.writefile) then
	local file = "__identify_" .. tostring(game.PlaceId) .. ".json"
	local ok = pcall(function()
		api.writefile(file, HttpService:JSONEncode(sanitizeForJson(result, 0, {})))
	end)
	if ok then
		wroteFile = file
	end
	say(ok and ("wrote " .. file) or "writefile failed")
end

-- Visible toast: SetCore can fail before CoreGui is ready, so retry without blocking.
local toastText = safeJsonString(verdict, 190)
	.. "\nFull report: F9 console"
	.. (wroteFile and (" + " .. wroteFile) or "")
task.spawn(function()
	for attempt = 1, 5 do
		local shown = pcall(function()
			game:GetService("StarterGui")
				:SetCore("SendNotification", { Title = "Potassium Identify", Text = toastText, Duration = 15 })
		end)
		if shown then
			break
		end
		if attempt < 5 then
			task.wait(0.5)
		end
	end
end)

-- Executor console mirror (optional API): one pcall per report line.
if available(api.rconsoleprint) then
	for _, line in ipairs(reportLines) do
		pcall(api.rconsoleprint, line .. "\n")
	end
end
