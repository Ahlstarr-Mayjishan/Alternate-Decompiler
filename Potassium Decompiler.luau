-- AHL portable exporter. Owner: Ahlstarr Mayijshan.
-- No external loader or HTTP decompiler is bundled. Failures are local to each script.
-- Overrides: getgenv().__AHL_EXPORT_OPTIONS = {Headless=true, OutputFormat="ahl"}
local env = getfenv()
if type(getgenv) == "function" then
	local ok, e = pcall(getgenv)
	if ok and type(e) == "table" then
		env = e
	end
end
local options = env.__AHL_EXPORT_OPTIONS or {}
local CONFIG = {
	OutputFormat = options.OutputFormat,
	Headless = options.Headless == true,
	OutputRoot = options.OutputRoot or ("potassium_export_" .. tostring(game.PlaceId)),
	YieldEvery = options.YieldEvery or 8,
	CooldownSeconds = options.CooldownSeconds or 0.02,
	VerifySeconds = options.VerifySeconds or 30,
	Root = options.Root or game,
}
local api = {
	writefile = writefile,
	readfile = readfile,
	delfile = delfile,
	makefolder = makefolder,
	getscripts = getscripts,
	getnilinstances = getnilinstances,
	getscripthash = getscripthash,
	gethiddenproperty = gethiddenproperty,
	getscriptbytecode = getscriptbytecode,
	decompile = decompile,
	iscclosure = iscclosure,
	identifyexecutor = identifyexecutor,
	gethui = gethui,
	saveinstance = options.SaveInstance or saveinstance,
}
local function available(value)
	return type(value) == "function"
end
local HttpService = game:GetService("HttpService")
local executorName, executorVersion = "Unknown executor", "unknown"
if available(api.identifyexecutor) then
	local ok, n, v = pcall(api.identifyexecutor)
	if ok then
		executorName = tostring(n)
		executorVersion = tostring(v or "unknown")
	end
end
local captured = env.__AHLSTARR_POTASSIUM_NATIVE_DECOMPILE
if available(captured) and available(api.iscclosure) then
	local ok, native = pcall(api.iscclosure, captured)
	if ok and native then
		api.decompile = captured
	end
end
local capability = {
	ahl = available(api.writefile),
	rbxlx = available(api.writefile) and available(api.readfile) and available(api.saveinstance),
	executor = executorName,
	missingCore = {},
	missingXml = {},
	optional = {},
}
capability.roblox = capability.rbxlx
if not available(api.writefile) then
	table.insert(capability.missingCore, "writefile (UNC/sUNC Filesystem)")
end
if not available(api.readfile) then
	table.insert(capability.missingXml, "readfile (UNC/sUNC Filesystem; verifies saved XML)")
end
if not available(api.saveinstance) then
	table.insert(
		capability.missingXml,
		"saveinstance with supported XML options (executor-specific, not a UNC/sUNC requirement)"
	)
end
for _, name in ipairs({
	"getscripts",
	"getnilinstances",
	"getscripthash",
	"gethiddenproperty",
	"getscriptbytecode",
	"decompile",
}) do
	capability.optional[name] = available(api[name])
end
local scriptClasses = { Script = true, LocalScript = true, ModuleScript = true }
local remoteClasses = { RemoteEvent = true, RemoteFunction = true, UnreliableRemoteEvent = true }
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
local function fullName(instance)
	local ok, name = pcall(instance.GetFullName, instance)
	return ok and name or tostring(property(instance, "Name") or "unnamed")
end
-- Identify Roblox-owned roots by reference, never by a game folder's name.
-- CoreGui may also contain executor/game UI, so preserve its other branches.
local systemRoots = {}
do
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
local function failureText(value)
	local lower = string.lower(value:match("^[^\r\n]*") or value)
	return lower:match("^%s*%-%-.*failed to decompile")
		or lower:match("^%s*%-%-.*decompilation failed")
		or lower:match("^%s*%-%-.*empty bytecode")
		or lower:match("^%s*%-%-.*https://lua%.expert/")
end
local function validUtf8(value)
	local ok, length = pcall(utf8.len, value)
	return ok and length ~= nil
end
local function arrayJson(items)
	local encoded = {}
	for _, item in ipairs(items) do
		table.insert(encoded, HttpService:JSONEncode(item))
	end
	return "[" .. table.concat(encoded, ",") .. "]"
end
local uiStatus, uiProgress, setBusy, uiFallback
local function status(message, ratio)
	print("[AHL Exporter] " .. message)
	if uiStatus then
		uiStatus.Text = message
	end
	if uiProgress and ratio then
		uiProgress.Size = UDim2.new(math.clamp(ratio, 0, 1), 0, 1, 0)
	end
end
local function collect()
	local scripts, remotes, seen = {}, {}, {}
	local systemMemo, excludedScripts, excludedRemotes = {}, 0, 0
	local rootSet = {}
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
	local function add(instance)
		if seen[instance] then
			return false
		end
		seen[instance] = true
		if CONFIG.Root ~= game and instance ~= CONFIG.Root then
			local ok, included = pcall(instance.IsDescendantOf, instance, CONFIG.Root)
			if not ok or not included then
				return false
			end
		end
		local class = property(instance, "ClassName")
		if systemInstance(instance) then
			if scriptClasses[class] then
				excludedScripts += 1
			elseif remoteClasses[class] then
				excludedRemotes += 1
			end
			return false
		end
		if scriptClasses[class] then
			table.insert(scripts, instance)
		elseif remoteClasses[class] then
			table.insert(remotes, instance)
		end
		return true
	end
	status("Scanning game scripts and remotes; excluding Roblox system libraries", 0)
	local ok, descendants = pcall(CONFIG.Root.GetDescendants, CONFIG.Root)
	if not ok or type(descendants) ~= "table" then
		error("Cannot enumerate game:GetDescendants(): " .. tostring(descendants))
	end
	add(CONFIG.Root)
	for i, instance in ipairs(descendants) do
		add(instance)
		if i % 1000 == 0 then
			task.wait()
		end
	end
	for _, name in ipairs({ "getscripts", "getnilinstances" }) do
		if available(api[name]) then
			local listed, values = pcall(api[name])
			if listed and type(values) == "table" then
				for index, instance in ipairs(values) do
					-- A nil-parented container can own scripts/remotes that are
					-- absent from game:GetDescendants() and the returned API list.
					if instance ~= game and not seen[instance] and add(instance) then
						local listedChildren, children = pcall(instance.GetDescendants, instance)
						if listedChildren and type(children) == "table" then
							for childIndex, child in ipairs(children) do
								add(child)
								if childIndex % 1000 == 0 then
									task.wait()
								end
							end
						end
					end
					if index % 1000 == 0 then
						task.wait()
					end
				end
			else
				warn("[AHL Exporter] " .. name .. " failed; using visible inventory")
			end
		end
	end
	local sortNames = {}
	for index, instance in ipairs(scripts) do
		sortNames[instance] = fullName(instance)
		if index % 1000 == 0 then
			task.wait()
		end
	end
	table.sort(scripts, function(a, b)
		return sortNames[a] < sortNames[b]
	end)
	local nodes, nodeByInstance = {}, {}
	local function hierarchyNode(instance)
		if instance == nil or instance == game then
			return nil
		end
		local chain, visited, current = {}, {}, instance
		while current and current ~= game and not nodeByInstance[current] do
			if visited[current] then
				error("Instance ancestry cycle")
			end
			visited[current] = true
			table.insert(chain, current)
			if #chain > 128 then
				error("Instance ancestry exceeds 128 levels")
			end
			current = property(current, "Parent")
		end
		local parent = current and nodeByInstance[current]
		for i = #chain, 1, -1 do
			local object = chain[i]
			local node = {
				id = ("n%06d"):format(#nodes + 1),
				parentId = parent and parent.id or nil,
				name = tostring(property(object, "Name") or "unnamed"),
				className = tostring(property(object, "ClassName") or "Folder"),
			}
			table.insert(nodes, node)
			nodeByInstance[object] = node
			parent = node
		end
		return nodeByInstance[instance]
	end
	local remoteRecords = {}
	for _, instance in ipairs(remotes) do
		local node = hierarchyNode(instance)
		table.insert(
			remoteRecords,
			{ nodeId = node.id, name = node.name, className = node.className, robloxPath = fullName(instance) }
		)
	end
	local stats = {
		discovered = #scripts,
		decompiled = 0,
		readable = 0,
		duplicate = 0,
		failed = 0,
		-- Legacy failed remains the total number of scripts without exported source.
		sourceUnavailable = 0,
		decompileFailed = 0,
		invalidSource = 0,
		uniqueSources = 0,
		excludedSystemScripts = excludedScripts,
		excludedSystemRemotes = excludedRemotes,
	}
	status(
		("Found %d game scripts, %d remotes; excluded %d Roblox system scripts"):format(
			#scripts,
			#remotes,
			excludedScripts
		),
		0
	)
	local sources, sourceByText, hashCache, records = {}, {}, {}, {}
	for index, instance in ipairs(scripts) do
		local node = hierarchyNode(instance)
		local props = {}
		if node.className == "Script" or node.className == "LocalScript" then
			local disabled = property(instance, "Disabled")
			if type(disabled) == "boolean" then
				props.Disabled = disabled
			end
		end
		if node.className == "Script" then
			local context = property(instance, "RunContext")
			local value = type(context) == "number" and context or (context and property(context, "Value"))
			if value ~= nil then
				props.RunContext = ({ [0] = "Legacy", [1] = "Server", [2] = "Client", [3] = "Plugin" })[value]
			end
		end
		if next(props) then
			node.properties = props
		end
		local hash
		if available(api.getscripthash) then
			local hashed, value = pcall(api.getscripthash, instance)
			if hashed and type(value) == "string" and #value > 0 then
				hash = value
			end
		end
		local source, reason, method, sourceStatus
		if hash and hashCache[hash] then
			source = hashCache[hash]
			method = "cached"
		else
			local value = property(instance, "Source")
			-- Replicated Script.Source can be readable but stripped to "".
			-- A successful property read alone must not claim code recovery.
			if type(value) == "string" and #value > 0 then
				source = value
				method = "readable"
			elseif available(api.decompile) then
				local emptyBytecode = false
				if available(api.getscriptbytecode) then
					local fetched, bytecode = pcall(api.getscriptbytecode, instance)
					emptyBytecode = fetched and type(bytecode) == "string" and #bytecode == 0
				end
				if emptyBytecode then
					reason = "Empty bytecode; no verifiable Source available"
					sourceStatus = "unavailable"
				else
					local decoded, result = pcall(api.decompile, instance)
					if decoded and type(result) == "string" and #result > 0 and not failureText(result) then
						source = result
						method = "decompiled"
					else
						reason = tostring(result)
						sourceStatus = "decompile_failed"
					end
					task.wait(CONFIG.CooldownSeconds)
				end
			else
				sourceStatus = "unavailable"
				reason =
					"Source inaccessible or empty: provide executor decompile (not a UNC/sUNC standard) or nonempty Script.Source"
			end
			if source and hash then
				hashCache[hash] = source
			end
		end
		if source and not validUtf8(source) then
			source = nil
			reason = "Returned source is not valid UTF-8"
			sourceStatus = "invalid_source"
			if hash then
				hashCache[hash] = nil
			end
		end
		if source then
			local sourceId = sourceByText[source]
			if sourceId then
				stats.duplicate += 1
				node.status = "duplicate"
			else
				sourceId = ("s%06d"):format(#sources + 1)
				table.insert(sources, { id = sourceId, source = source })
				sourceByText[source] = sourceId
				stats.uniqueSources += 1
				if method == "decompiled" then
					stats.decompiled += 1
				else
					stats.readable += 1
				end
				node.status = method
			end
			node.sourceId = sourceId
		else
			node.status = "failed"
			node.sourceStatus = sourceStatus
			node.error = reason
			stats.failed += 1
			if sourceStatus == "unavailable" then
				stats.sourceUnavailable += 1
			elseif sourceStatus == "decompile_failed" then
				stats.decompileFailed += 1
			else
				stats.invalidSource += 1
			end
		end
		table.insert(records, {
			nodeId = node.id,
			name = node.name,
			className = node.className,
			status = node.status,
			sourceStatus = sourceStatus,
			error = reason,
			robloxPath = if source then nil else fullName(instance),
			runContext = props.RunContext,
		})
		if index % CONFIG.YieldEvery == 0 or index == #scripts then
			status(
				("Scripts %d/%d · missing source %d · decompile failed %d · remotes %d"):format(
					index,
					#scripts,
					stats.failed,
					stats.decompileFailed,
					#remotes
				),
				index / math.max(#scripts, 1)
			)
			task.wait()
		end
		-- No failure counter can terminate this loop.
	end
	return {
		schemaVersion = 2,
		hierarchyFormat = "potassium-nodes-v2",
		nodes = nodes,
		sources = sources,
		executor = executorName,
		executorVersion = executorVersion,
		placeId = game.PlaceId,
		gameId = game.GameId,
		generatedAtUnix = os.time(),
		stats = stats,
		scripts = records,
		remotes = remoteRecords,
		remoteCount = #remoteRecords,
		capabilities = capability,
	}
end
local function writeAhl(report)
	local packet = {
		format = "potassium-ahl",
		formatVersion = 1,
		schemaVersion = 2,
		hierarchyFormat = report.hierarchyFormat,
		placeId = report.placeId,
		gameId = report.gameId,
		executor = report.executor,
		stats = report.stats,
		generatedAtUnix = report.generatedAtUnix,
		scope = "scripts-remotes-and-ancestors",
		robloxSystemLibraries = "excluded",
		fallbackReason = report.fallbackReason,
	}
	local encoded = HttpService:JSONEncode(packet)
	encoded = encoded:sub(1, -2)
		.. ',"nodes":'
		.. arrayJson(report.nodes)
		.. ',"sources":'
		.. arrayJson(report.sources)
		.. "}"
	local path = CONFIG.OutputRoot .. ".ahl"
	api.writefile(path, encoded)
	report.outputFile = path
	report.outputFormat = "ahl"
	return path
end
local function savePlace(allowBinary)
	local path = CONFIG.OutputRoot .. ".rbxlx"
	local stagedPath
	local nativePotassium = false
	if not options.SaveInstance and executorName:lower():find("potassium", 1, true) and available(api.iscclosure) then
		local ok, native = pcall(api.iscclosure, api.saveinstance)
		nativePotassium = ok and native == true
	end
	if nativePotassium and allowBinary then
		local token = HttpService:GenerateGUID(false):gsub("[^%w]", "")
		stagedPath = CONFIG.OutputRoot .. "_saving_" .. token:sub(1, 12) .. ".rbxl"
		path = stagedPath
	end
	-- Potassium's native API accepts (object, options); installed Lua XML
	-- adapters use the single options-table contract instead.
	local result
	if nativePotassium then
		result = api.saveinstance(CONFIG.Root, {
			FileName = path,
			Decompile = true,
			NilInstances = available(api.getnilinstances),
			SavePlayers = true,
			RemovePlayerCharacters = false,
			ShowStatus = false,
			MaxThreads = 3,
			DecompileIgnore = { "CorePackages", "CoreGui" },
		})
	else
		result = api.saveinstance({
			FilePath = CONFIG.OutputRoot,
			Mode = "full",
			mode = "full",
			Decompile = true,
			SavePlayers = true,
			RemovePlayerCharacters = false,
			ShowStatus = false,
			Binary = false,
			NilInstances = available(api.getnilinstances),
			IgnoreList = systemRoots,
			DecompileIgnore = systemRoots,
		})
	end
	local deadline = os.clock() + CONFIG.VerifySeconds
	repeat
		local ok, data = pcall(api.readfile, path)
		if type(result) == "string" and (result:match("<roblox%s") or result:sub(1, 8) == "<roblox!") then
			ok, data = true, result
		end
		if ok and type(data) == "string" then
			local savedFormat
			if data:match("<roblox%s") and data:match("</roblox>%s*$") then
				savedFormat = "rbxlx"
			elseif
				allowBinary
				and data:sub(1, 14) == "<roblox!\137\255\r\n\26\n"
				and #data >= 57
				and data:sub(-9) == "</roblox>"
			then
				savedFormat = "rbxl"
			end
			if savedFormat then
				local output = CONFIG.OutputRoot .. "." .. savedFormat
				if output ~= path or type(result) == "string" then
					api.writefile(output, data)
				end
				if stagedPath and available(api.delfile) then
					pcall(api.delfile, stagedPath)
				end
				return output, savedFormat
			end
		end
		task.wait(0.1)
	until os.clock() >= deadline
	error(
		"saveinstance did not produce complete "
			.. (allowBinary and "Roblox place" or "XML")
			.. " at "
			.. path
			.. "; check the installed saveinstance API and its options"
	)
end
local function runExport(format)
	if not capability.ahl then
		error("Missing required API: " .. table.concat(capability.missingCore, ", "))
	end
	local outputDirectory, packagingNote
	if not options.OutputRoot then
		local token = HttpService:GenerateGUID(false):gsub("[^%w]", "")
		CONFIG.OutputRoot = "potassium_export_" .. tostring(game.PlaceId) .. "_" .. token:sub(1, 12)
		if format ~= "legacy" then
			local made, result = false, "makefolder unavailable"
			if available(api.makefolder) then
				made, result = pcall(api.makefolder, CONFIG.OutputRoot)
				made = made and result ~= false
			end
			if made then
				outputDirectory = CONFIG.OutputRoot
				CONFIG.OutputRoot ..= "/export"
			else
				packagingNote = "Folder packaging unavailable (" .. tostring(result) .. "); using flat files."
				warn("[AHL Exporter] " .. packagingNote)
			end
		end
	end
	if (format == "rbxlx" or format == "roblox") and capability.rbxlx then
		status("Saving Roblox place with executor saveinstance", 0)
		local ok, result, savedFormat = pcall(savePlace, format == "roblox")
		if ok then
			status("Saved " .. result, 1)
			return {
				outputFormat = savedFormat,
				outputFile = result,
				capabilities = capability,
				outputDirectory = outputDirectory,
				packagingNote = packagingNote,
			}
		end
		status("Roblox place save failed; preparing AHL fallback", 0)
		local report = collect()
		report.outputDirectory, report.packagingNote = outputDirectory, packagingNote
		report.fallbackReason = tostring(result)
		writeAhl(report)
		status("Roblox place save failed; saved " .. report.outputFile, 1)
		if uiFallback then
			uiFallback(report.fallbackReason)
		end
		return report
	end
	local report = collect()
	report.outputDirectory, report.packagingNote = outputDirectory, packagingNote
	if format == "rbxlx" or format == "roblox" then
		report.fallbackReason = "Roblox place unavailable: " .. table.concat(capability.missingXml, ", ")
	end
	if format == "legacy" then
		if not available(api.makefolder) then
			error("Legacy directories require makefolder; use AHL instead")
		end
		pcall(api.makefolder, CONFIG.OutputRoot)
		pcall(api.makefolder, CONFIG.OutputRoot .. "/sources")
		local sourceMap = {}
		for _, source in ipairs(report.sources) do
			sourceMap[source.id] = "sources/" .. source.id .. ".luau"
			api.writefile(CONFIG.OutputRoot .. "/" .. sourceMap[source.id], source.source)
		end
		for _, node in ipairs(report.nodes) do
			node.sourceFile = sourceMap[node.sourceId]
			node.sourceId = nil
		end
		local packet = {
			schemaVersion = 2,
			hierarchyFormat = report.hierarchyFormat,
			placeId = report.placeId,
			stats = report.stats,
		}
		local encoded = HttpService:JSONEncode(packet)
		api.writefile(
			CONFIG.OutputRoot .. "/manifest.json",
			encoded:sub(1, -2) .. ',"nodes":' .. arrayJson(report.nodes) .. "}"
		)
		report.outputFile = CONFIG.OutputRoot .. "/manifest.json"
		report.outputFormat = "legacy"
	else
		writeAhl(report)
	end
	status(
		("Saved %s · scripts %d · missing %d (unavailable %d, decompile failed %d, invalid %d) · remotes %d"):format(
			report.outputFile,
			report.stats.discovered,
			report.stats.failed,
			report.stats.sourceUnavailable,
			report.stats.decompileFailed,
			report.stats.invalidSource,
			report.remoteCount
		),
		1
	)
	if uiStatus then
		uiStatus.Text = ("Scripts %d · missing source %d\nDecompile failed %d · remotes %d"):format(
			report.stats.discovered,
			report.stats.failed,
			report.stats.decompileFailed,
			report.remoteCount
		)
	end
	return report
end

-- Diagnostic copies only: never reparent hierarchy nodes or change source references.
local function writeMissingSourceReports(report)
	if not report.stats or report.stats.failed == 0 then
		return
	end
	local directory = (report.outputDirectory or CONFIG.OutputRoot .. "_reports") .. "/missing-source"
	if report.outputFormat == "legacy" then
		directory = CONFIG.OutputRoot .. "/missing-source"
	end
	if not available(api.makefolder) then
		error("Missing-source reports skipped: makefolder unavailable; source outcomes remain in AHL/manifest")
	end
	if not report.outputDirectory and report.outputFormat ~= "legacy" then
		local ok, result = pcall(api.makefolder, CONFIG.OutputRoot .. "_reports")
		if not ok or result == false then
			error("Missing-source report folder unavailable: " .. tostring(result))
		end
	end
	local made, result = pcall(api.makefolder, directory)
	if not made or result == false then
		error("Missing-source report folder unavailable: " .. tostring(result))
	end
	local groups = { ["suspected-server"] = {}, unavailable = {}, ["decompile-failed"] = {}, ["invalid-source"] = {} }
	local byId = {}
	for index, node in ipairs(report.nodes) do
		byId[node.id] = node
		if index % 200 == 0 then
			task.wait()
		end
	end
	for index, record in ipairs(report.scripts) do
		if record.status == "failed" then
			local group = if record.sourceStatus == "decompile_failed"
				then "decompile-failed"
				elseif record.sourceStatus == "invalid_source" then "invalid-source"
				elseif
					record.className == "Script" and (record.runContext == "Legacy" or record.runContext == "Server")
				then "suspected-server"
				else "unavailable"
			local copy = table.clone(record)
			copy.parentId = byId[record.nodeId].parentId
			copy.classification = group
			table.insert(groups[group], copy)
		end
		if index % 200 == 0 then
			task.wait()
		end
	end
	local lines = {
		"# Missing source diagnostics",
		"These reports are diagnostic copies. Original hierarchy and available source references are preserved in the export.",
		"suspected-server means unavailable source on Script with observed RunContext Legacy/Server. It is unconfirmed; empty bytecode alone does not prove server-side/FE code. Unknown contexts, LocalScript and ModuleScript remain unavailable. No source recovery is implied.",
		"Each JSON record preserves the original error, node/parent ID, Roblox path and observed RunContext where available.",
	}
	for _, group in ipairs({ "suspected-server", "unavailable", "decompile-failed", "invalid-source" }) do
		local records = groups[group]
		if #records > 0 then
			api.writefile(directory .. "/" .. group .. ".json", arrayJson(records))
			table.insert(lines, ("- [%s.json](%s.json): %d"):format(group, group, #records))
		end
	end
	api.writefile(directory .. "/summary.md", table.concat(lines, "\n\n") .. "\n")
	report.missingSourceReport = directory .. "/summary.md"
end
local function oneExportAtATime(work, ...)
	local key = "__AHL_ACTIVE_EXPORT_THREAD"
	local active = rawget(env, key)
	if type(active) == "thread" and coroutine.status(active) ~= "dead" then
		error("Một lượt xuất đang chạy. Hãy đợi lượt hiện tại kết thúc.", 0)
	end
	local owner = coroutine.running()
	rawset(env, key, owner)
	local ok, result = pcall(work, ...)
	if rawget(env, key) == owner then
		rawset(env, key, nil)
	end
	if not ok then
		error(result, 0)
	end
	return result
end

local function exportWithGuide(format)
	local report = runExport(format)
	local diagnosticsOk, diagnosticsError = pcall(writeMissingSourceReports, report)
	if not diagnosticsOk then
		report.diagnosticWarning = "Export saved; diagnostic reports incomplete: " .. tostring(diagnosticsError)
		warn("[AHL Exporter] " .. report.diagnosticWarning)
	end
	local isManifest = report.outputFormat == "legacy"
	local guidePath = if report.outputDirectory
		then report.outputDirectory .. "/HUONG-DAN-CHUYEN-DOI.md"
		else report.outputFile .. ".md"
	local inputHint = if isManifest
		then "Chọn `manifest.json` trong Potassium Rojo TUI. Giữ thư mục `sources/` cạnh manifest."
		else "Kéo file `" .. report.outputFile .. "` lên potassium-rojo-tui.exe."
	local lines = {
		"# Chuyển dữ liệu thô thành dự án Rojo",
		"",
		inputHint,
		"Nhấn C, kiểm tra thư mục đích và xác nhận. Mở thư mục kết quả có `default.project.json` và `src/` để làm việc với Rojo.",
		"Nếu thư mục đã có hai mục trên thì bước chuyển đổi đã xong. Khi có chỉ mục, mở `_ref/INDEX.md` để tra cứu.",
	}
	if report.packagingNote then
		table.insert(lines, report.packagingNote)
	end
	if options.OutputRoot then
		table.insert(
			lines,
			"OutputRoot được chỉ định giữ cách đặt tên cũ: đuôi .ahl/.rbxlx/.rbxl được nối vào stem; không tự chuyển stem thành thư mục."
		)
	end
	if report.missingSourceReport then
		table.insert(
			lines,
			"Báo cáo chẩn đoán source thiếu: `"
				.. report.missingSourceReport
				.. "`. suspected-server chỉ là nghi vấn từ Script RunContext Legacy/Server; không xác nhận FE và không khôi phục source."
		)
	elseif report.diagnosticWarning then
		table.insert(lines, report.diagnosticWarning)
	end
	if report.stats then
		table.insert(
			lines,
			("Script không có source xuất được: %d; source không khả dụng: %d; giải biên dịch báo lỗi: %d; source không hợp lệ: %d."):format(
				report.stats.failed,
				report.stats.sourceUnavailable,
				report.stats.decompileFailed,
				report.stats.invalidSource
			)
		)
		table.insert(
			lines,
			"Source không khả dụng gồm bytecode rỗng hoặc không đọc được Source khi thiếu API giải biên dịch. Đây không phải bằng chứng đã khôi phục source; node và hierarchy vẫn được giữ. Trường stats.failed giữ nghĩa tổng thiếu source để tương thích bản cũ."
		)
	end
	local ok, reason = pcall(api.writefile, guidePath, table.concat(lines, "\n\n") .. "\n")
	report.guideFile = if ok then guidePath else nil
	if not ok then
		report.guideWarning = "Export saved; conversion guide unavailable: " .. tostring(reason)
		warn("[AHL Exporter] Could not write conversion guide: " .. tostring(reason))
	end
	return report
end

local function showUI()
	if not Instance or not Color3 or not UDim2 then
		return false
	end
	local parent
	if available(api.gethui) then
		local ok, p = pcall(api.gethui)
		if ok then
			parent = p
		end
	end
	if not parent then
		local ok, p = pcall(function()
			return game:GetService("Players").LocalPlayer:WaitForChild("PlayerGui", 5)
		end)
		if ok then
			parent = p
		end
	end
	if not parent then
		return false
	end
	local gui = Instance.new("ScreenGui")
	gui.Name = "AhlExportPicker"
	gui.ResetOnSpawn = false
	local parented = pcall(function()
		gui.Parent = parent
	end)
	if not parented then
		gui:Destroy()
		return false
	end
	local function create(class, properties, container)
		local object = Instance.new(class)
		for k, v in pairs(properties) do
			object[k] = v
		end
		object.Parent = container
		return object
	end
	local fg = Color3.fromRGB(231, 234, 242)
	local panel = create("Frame", {
		AnchorPoint = Vector2.new(0.5, 0.5),
		Position = UDim2.fromScale(0.5, 0.5),
		Size = UDim2.new(0.9, 0, 0, 390),
		BackgroundColor3 = Color3.fromRGB(24, 27, 35),
		BorderSizePixel = 0,
	}, gui)
	create("UISizeConstraint", { MaxSize = Vector2.new(560, 390), MinSize = Vector2.new(280, 390) }, panel)
	create("UICorner", { CornerRadius = UDim.new(0, 12) }, panel)
	local function label(text, y, height)
		return create("TextLabel", {
			Text = text,
			Position = UDim2.new(0, 20, 0, y),
			Size = UDim2.new(1, -40, 0, height),
			BackgroundTransparency = 1,
			TextColor3 = fg,
			Font = Enum.Font.Gotham,
			TextSize = 14,
			TextWrapped = true,
			TextXAlignment = Enum.TextXAlignment.Left,
		}, panel)
	end
	label("AHL / Roblox Export", 16, 28).TextSize = 21
	label(executorName .. " · choose output format", 48, 26)
	local function button(text, y, enabled)
		local b = create("TextButton", {
			Text = text,
			Position = UDim2.new(0, 20, 0, y),
			Size = UDim2.new(1, -40, 0, 48),
			BackgroundColor3 = enabled and Color3.fromRGB(48, 65, 88) or Color3.fromRGB(40, 42, 48),
			TextColor3 = enabled and fg or Color3.fromRGB(128, 130, 140),
			Font = Enum.Font.Gotham,
			TextSize = 15,
			AutoButtonColor = enabled,
			Active = enabled,
		}, panel)
		create("UICorner", { CornerRadius = UDim.new(0, 7) }, b)
		return b
	end
	local ahl = button("Export .ahl — portable scripts and remotes", 90, capability.ahl)
	local xml = button("Export Roblox place (.rbxl / .rbxlx)", 146, capability.rbxlx)
	local info = label("", 205, 72)
	info.Text = not capability.ahl and ("Cannot export. Required: " .. table.concat(capability.missingCore, ", "))
		or (
			not capability.rbxlx and ("RBXLX unavailable. Missing: " .. table.concat(capability.missingXml, ", "))
			or "AHL filters system libraries. RBXLX content depends on the executor; AHL is used if saving fails."
		)
	if not available(api.decompile) then
		info.Text ..= "\nNo decompile API: readable Source is used; inaccessible sources are marked missing."
	end
	local rail = create("Frame", {
		Position = UDim2.new(0, 20, 0, 287),
		Size = UDim2.new(1, -40, 0, 5),
		BackgroundColor3 = Color3.fromRGB(48, 50, 60),
		BorderSizePixel = 0,
	}, panel)
	uiProgress = create(
		"Frame",
		{ Size = UDim2.new(0, 0, 1, 0), BackgroundColor3 = Color3.fromRGB(118, 174, 228), BorderSizePixel = 0 },
		rail
	)
	uiStatus = label("Ready", 301, 56)
	local close = create("TextButton", {
		Text = "Close",
		Position = UDim2.new(1, -82, 0, 358),
		Size = UDim2.fromOffset(62, 24),
		BackgroundTransparency = 1,
		TextColor3 = fg,
		Font = Enum.Font.Gotham,
		TextSize = 13,
	}, panel)
	local busy = false
	setBusy = function(value)
		busy = value
		ahl.Active = not value and capability.ahl
		xml.Active = not value and capability.rbxlx
		ahl.AutoButtonColor = ahl.Active
		xml.AutoButtonColor = xml.Active
		if value then
			uiProgress.Size = UDim2.new(0.02, 0, 1, 0)
		end
	end
	uiFallback = function(reason)
		info.Text = "Saved AHL fallback. RBXLX error: " .. reason
	end
	local function begin(format)
		if busy or not capability[format] then
			return
		end
		setBusy(true)
		task.spawn(function()
			local ok, result = pcall(oneExportAtATime, exportWithGuide, format)
			if not ok then
				status("Export failed: " .. tostring(result), 0)
			end
			setBusy(false)
		end)
	end
	ahl.Activated:Connect(function()
		begin("ahl")
	end)
	xml.Activated:Connect(function()
		begin("roblox")
	end)
	close.Activated:Connect(function()
		if not busy then
			gui:Destroy()
			uiStatus = nil
			uiProgress = nil
		end
	end)
	return true
end
env.__AHL_EXPORT_CAPABILITIES = capability
if not CONFIG.Headless and not CONFIG.OutputFormat then
	local ok, shown = pcall(showUI)
	if ok and shown then
		return { capabilities = capability, ui = true }
	end
	warn("[AHL Exporter] GUI unavailable; using AHL console fallback. " .. (ok and "" or tostring(shown)))
end
if not capability.ahl then
	local message = "Missing required API: " .. table.concat(capability.missingCore, ", ")
	warn("[AHL Exporter] " .. message)
	return { capabilities = capability, error = message }
end
local format = CONFIG.OutputFormat or "ahl"
if format ~= "ahl" and format ~= "rbxlx" and format ~= "roblox" and format ~= "legacy" then
	error("OutputFormat must be ahl, roblox, rbxlx or legacy")
end
return oneExportAtATime(exportWithGuide, format)
