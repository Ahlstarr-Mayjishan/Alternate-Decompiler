-- Owner: Ahlstarr Mayijshan
-- Potassium Native Decompile Exporter (canonical product script).
-- Runs inside Potassium. Prefers the native C decompile closure; dumps bytecode on
-- failure so offline Tovek can fill sources without re-entering the game.

local env = getgenv()

local function oneExportAtATime(work, ...)
	local key = "__AHL_ACTIVE_EXPORT_THREAD"
	local active = rawget(env, key)
	if type(active) == "thread" and coroutine.status(active) ~= "dead" then
		error("An export is already running. Wait for the current export to finish.", 0)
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

local function runExport()
	local CONFIG = {
		OutputRoot = "potassium_native_decompile_" .. tostring(game.PlaceId),
		YieldEvery = 4,
		RemoteScanYieldEvery = 200,
		CooldownSeconds = 0.5,
		-- Set to nil to never abort early; when native decompile fails repeatedly with valid
		-- bytecode, degrade cleanly to bytecode-only dumping for offline Tovek instead of stopping.
		DegradeAfterFailures = 12,
		MaxConsecutiveFailures = nil,
		OverwriteCachedSources = false,
		-- Rerunning on the same place keeps the scripts and remotes of earlier runs in this folder (one cumulative
		-- manifest). A record is replaced only when this run sees the same robloxPath again. false = start fresh.
		KeepPreviousRuns = true,

		-- Remote scan never calls game:GetDescendants().
		RunRemoteInventory = true,
		ScanWorkspaceForRemotes = false,
		ScanPlayersForRemotes = false,
		RunScriptDecompile = true,

		MaxScriptsToProcess = nil,

		SkipClassNames = {
			-- LocalScript = true,
		},

		LightweightFinalManifest = true,
		WriteProgressCheckpoint = true,

		-- Save bytecode beside failed (and optionally successful) decompiles for Tovek.
		DumpBytecodeOnFailure = true,
		DumpBytecodeAlways = false,
		BytecodeUsesRobloxEncoding = true,
	}

	local HttpService = game:GetService("HttpService")

	local function assertFunction(name, value)
		assert(type(value) == "function", ("Potassium API '%s' is unavailable"):format(name))
		return value
	end

	local identifyExecutor = assertFunction("identifyexecutor", identifyexecutor)
	local getScripts = assertFunction("getscripts", getscripts)
	local getScriptHash = assertFunction("getscripthash", getscripthash)
	local writeFile = assertFunction("writefile", writefile)
	local appendFile = assertFunction("appendfile", appendfile)
	local readFile = assertFunction("readfile", readfile)
	local makeFolder = assertFunction("makefolder", makefolder)
	local isFolder = assertFunction("isfolder", isfolder)
	local isFile = assertFunction("isfile", isfile)

	local getScriptBytecode = typeof(getscriptbytecode) == "function" and getscriptbytecode or nil

	local executorName, executorVersion = identifyExecutor()
	assert(
		string.find(string.lower(tostring(executorName)), "potassium", 1, true),
		"This exporter is intended for Potassium"
	)

	local function isNativePotassiumDecompiler(candidate)
		if type(candidate) ~= "function" then
			return false
		end
		if type(iscclosure) == "function" then
			local ok, result = pcall(iscclosure, candidate)
			return ok and result == true
		end
		return false
	end

	local nativeDecompile = env.__AHLSTARR_POTASSIUM_NATIVE_DECOMPILE
	if not isNativePotassiumDecompiler(nativeDecompile) then
		nativeDecompile = rawget(env, "decompile")
	end

	assert(
		isNativePotassiumDecompiler(nativeDecompile),
		table.concat({
			"Potassium's native decompile function is missing or has been overwritten.",
			"Restart/reinject Potassium, then run this exporter before Better Decompiler.luau",
			"or any script that assigns getgenv().decompile.",
		}, " ")
	)

	env.__AHLSTARR_POTASSIUM_NATIVE_DECOMPILE = nativeDecompile

	local function ensureFolder(path)
		if not isFolder(path) then
			makeFolder(path)
		end
	end

	local function safeFullName(instance)
		local ok, result = pcall(instance.GetFullName, instance)
		if ok then
			return result
		end
		return instance.Name
	end

	local function pathSegments(instance)
		local parts = {}
		local current = instance
		while current and current ~= game do
			table.insert(parts, 1, current.Name)
			current = current.Parent
		end
		return parts
	end

	local function safeHash(scriptInstance)
		local ok, result = pcall(getScriptHash, scriptInstance)
		if ok and type(result) == "string" and #result > 0 then
			return result
		end
		return nil, tostring(result)
	end

	local function looksLikeDecompilerFailure(source)
		if type(source) ~= "string" then
			return true
		end
		local matched = false
		local comments = 0
		for line in (source .. "\n"):gmatch("([^\r\n]*)\r?\n") do
			local trimmed = line:match("^%s*(.-)%s*$") or ""
			if trimmed ~= "" then
				if trimmed:sub(1, 2) == "--" then
					comments += 1
					if comments <= 12 then
						local lower = string.lower(trimmed:sub(1, 256))
						if
							string.find(lower, "https://lua.expert/", 1, true) ~= nil
							or string.find(lower, "empty bytecode", 1, true) ~= nil
							or string.find(lower, "bytecode version", 1, true) ~= nil
							or string.find(lower, "failed to decompile", 1, true) ~= nil
							or string.find(lower, "decompilation failed", 1, true) ~= nil
							or string.find(lower, "deserialization failed", 1, true) ~= nil
							or string.find(lower, "decompiler error", 1, true) ~= nil
						then
							matched = true
						end
					end
				else
					return false
				end
			end
		end
		return matched
	end

	local function maybeCollectGarbage(everyN, counter)
		if everyN and counter % everyN == 0 and type(collectgarbage) == "function" then
			pcall(collectgarbage, "collect")
		end
	end

	local function walkDescendants(root, visit, yieldEvery, onYield)
		local frames = { { node = root, children = nil, index = 0 } }
		local visited = 0
		while #frames > 0 do
			local frame = frames[#frames]
			if not frame.children then
				local ok, children = pcall(function()
					return frame.node:GetChildren()
				end)
				if not ok then
					table.remove(frames)
					continue
				end
				frame.children = children
			end
			frame.index += 1
			local child = frame.children[frame.index]
			if not child then
				frame.children = nil
				table.remove(frames)
			else
				frame.children[frame.index] = nil
				visited += 1
				visit(child, visited)
				frames[#frames + 1] = { node = child, children = nil, index = 0 }
				if yieldEvery and visited % yieldEvery == 0 then
					if onYield then
						onYield(visited, #frames)
					end
					task.wait()
				end
			end
		end
		return visited
	end

	local function writeCheckpoint(message)
		if not CONFIG.WriteProgressCheckpoint then
			return
		end
		local line = HttpService:JSONEncode({
			atUnix = (function()
				local ok, t = pcall(os.time)
				return ok and t or 0
			end)(),
			message = message,
		})
		appendFile(CONFIG.OutputRoot .. "/crash_probe.log", line .. "\n")
	end

	local function dumpBytecode(scriptInstance, cacheKey)
		if not getScriptBytecode then
			return nil, "getscriptbytecode unavailable"
		end
		local ok, result = pcall(getScriptBytecode, scriptInstance)
		if not ok or type(result) ~= "string" or #result == 0 then
			return nil, tostring(result)
		end
		local relative = "bytecode/" .. cacheKey .. ".bin"
		local path = CONFIG.OutputRoot .. "/" .. relative
		writeFile(path, result)
		return relative, nil
	end

	-- RESUME-BEGIN
	-- Earlier runs on the same OutputRoot. Their records are carried into this run's manifest unless this run
	-- sees the same key again (robloxPath for scripts, className|robloxPath for remotes). manifest.previous.jsonl
	-- holds the carry while a run is in progress, so a crash or kick mid-run loses nothing.
	local function scriptKey(record)
		local path = record.robloxPath
		if type(path) ~= "string" or path == "" then
			if type(record.pathSegments) ~= "table" then
				return nil
			end
			path = table.concat(record.pathSegments, ".")
		end
		return path
	end

	local function remoteKey(record)
		local path = scriptKey(record)
		if path == nil then
			return nil
		end
		return tostring(record.className) .. "|" .. path
	end

	local function readRecords(path, decode, keyOf)
		local out = {}
		if not isFile(path) then
			return out
		end
		local okRead, text = pcall(readFile, path)
		if not okRead or type(text) ~= "string" then
			return out
		end
		local lines = 0
		for line in string.gmatch(text, "[^\r\n]+") do
			local okDecode, value = pcall(decode, line)
			if okDecode and type(value) == "table" and keyOf(value) ~= nil then
				out[#out + 1] = value
			end
			lines = lines + 1
			if lines % 500 == 0 then
				task.wait()
			end
		end
		return out
	end

	-- Every record of a key found in `newer` replaces all records of that key in `older` (duplicate siblings stay).
	local function mergeByKey(older, newer, keyOf)
		local inNewer = {}
		for _, record in ipairs(newer) do
			inNewer[keyOf(record)] = true
		end
		local out = {}
		for _, record in ipairs(older) do
			if not inNewer[keyOf(record)] then
				out[#out + 1] = record
			end
		end
		for _, record in ipairs(newer) do
			out[#out + 1] = record
		end
		return out
	end

	local function encodeLines(records, encode)
		local lines = {}
		for index, record in ipairs(records) do
			local ok, line = pcall(encode, record)
			if ok then
				lines[#lines + 1] = line
			end
			if index % 500 == 0 then
				task.wait()
			end
		end
		if #lines == 0 then
			return ""
		end
		return table.concat(lines, "\n") .. "\n"
	end

	-- Loads the carry (earlier runs) and saves it to <name>.previous.jsonl before <name>.partial.jsonl is cleared.
	local function loadCarry(root, name, decode, encode, keyOf)
		local previousPath = root .. "/" .. name .. ".previous.jsonl"
		local carry = mergeByKey(
			readRecords(previousPath, decode, keyOf),
			readRecords(root .. "/" .. name .. ".partial.jsonl", decode, keyOf),
			keyOf
		)
		writeFile(previousPath, encodeLines(carry, encode))
		return carry
	end

	-- Records of the carry that this run did not see, marked carriedOver (the folder keeps them).
	local function unseenCarry(carry, seen, keyOf)
		local out = {}
		for _, record in ipairs(carry) do
			if not seen[keyOf(record)] then
				record.carriedOver = true
				out[#out + 1] = record
			end
		end
		return out
	end
	-- RESUME-END

	ensureFolder(CONFIG.OutputRoot)
	ensureFolder(CONFIG.OutputRoot .. "/sources")
	ensureFolder(CONFIG.OutputRoot .. "/errors")
	ensureFolder(CONFIG.OutputRoot .. "/bytecode")
	local runStartedUnix = (function()
		local ok, t = pcall(os.time)
		return ok and t or 0
	end)()
	local jsonDecode = function(line)
		return HttpService:JSONDecode(line)
	end
	local jsonEncode = function(value)
		return HttpService:JSONEncode(value)
	end
	local carriedScripts, carriedRemotes = {}, {}
	if CONFIG.KeepPreviousRuns then
		print("[Potassium Native Exporter] phase=load-previous-runs")
		carriedScripts = loadCarry(CONFIG.OutputRoot, "manifest", jsonDecode, jsonEncode, scriptKey)
		carriedRemotes = loadCarry(CONFIG.OutputRoot, "remotes", jsonDecode, jsonEncode, remoteKey)
		print(
			("[Potassium Native Exporter] previous runs: scripts=%d remotes=%d"):format(
				#carriedScripts,
				#carriedRemotes
			)
		)
	end
	local seenScripts, seenRemotes = {}, {}
	writeFile(CONFIG.OutputRoot .. "/manifest.partial.jsonl", "")
	writeFile(CONFIG.OutputRoot .. "/remotes.partial.jsonl", "")
	writeFile(CONFIG.OutputRoot .. "/crash_probe.log", "")

	local remoteClasses = {
		RemoteEvent = true,
		RemoteFunction = true,
		UnreliableRemoteEvent = true,
		BindableEvent = true,
		BindableFunction = true,
	}

	local remoteRecords = {}
	local remoteCount = 0

	local function remoteScanRoots()
		local names = {
			"ReplicatedStorage",
			"ReplicatedFirst",
			"StarterGui",
			"StarterPack",
			"StarterPlayer",
			"Lighting",
			"SoundService",
			"Teams",
			"Chat",
			"TextChatService",
			"MaterialService",
		}
		if CONFIG.ScanWorkspaceForRemotes then
			table.insert(names, 1, "Workspace")
		end
		local roots = {}
		for _, name in ipairs(names) do
			local ok, service = pcall(function()
				return game:GetService(name)
			end)
			if ok and service then
				roots[#roots + 1] = service
			end
		end
		if CONFIG.ScanPlayersForRemotes then
			local players = game:GetService("Players")
			for _, player in ipairs(players:GetPlayers()) do
				roots[#roots + 1] = player
			end
		end
		return roots
	end

	if CONFIG.RunRemoteInventory then
		writeCheckpoint("begin_remote_inventory")
		print("[Potassium Native Exporter] phase=remote-scan (not the whole place)")
		for _, root in ipairs(remoteScanRoots()) do
			print(("[Potassium Native Exporter] remote-scan root=%s"):format(root.Name))
			writeCheckpoint("remote_root=" .. root.Name)
			walkDescendants(
				root,
				function(instance)
					if remoteClasses[instance.ClassName] then
						remoteCount += 1
						local record = {
							index = remoteCount,
							name = instance.Name,
							className = instance.ClassName,
							robloxPath = safeFullName(instance),
							pathSegments = pathSegments(instance),
							lastSeenUnix = runStartedUnix,
						}
						seenRemotes[remoteKey(record)] = true
						remoteRecords[#remoteRecords + 1] = record
						appendFile(
							CONFIG.OutputRoot .. "/remotes.partial.jsonl",
							HttpService:JSONEncode(record) .. "\n"
						)
					end
				end,
				CONFIG.RemoteScanYieldEvery,
				function(visited, depth)
					print(
						("[Potassium Native Exporter] remote-scan root=%s visited=%d remotes=%d depth=%d"):format(
							root.Name,
							visited,
							remoteCount,
							depth
						)
					)
					maybeCollectGarbage(1, visited)
				end
			)
		end
		print(("[Potassium Native Exporter] phase=remote-scan done remotes=%d"):format(#remoteRecords))
		writeCheckpoint(("end_remote_inventory count=%d"):format(#remoteRecords))
	else
		warn("[Potassium Native Exporter] Remote inventory SKIPPED (RunRemoteInventory=false)")
	end

	-- Remotes from earlier runs that this scan did not see stay in the folder.
	local carriedRemoteCount = 0
	do
		local extra = unseenCarry(carriedRemotes, seenRemotes, remoteKey)
		for _, record in ipairs(extra) do
			remoteCount += 1
			record.index = remoteCount
			remoteRecords[#remoteRecords + 1] = record
		end
		carriedRemoteCount = #extra
		if #extra > 0 then
			appendFile(CONFIG.OutputRoot .. "/remotes.partial.jsonl", encodeLines(extra, jsonEncode))
		end
	end
	table.sort(remoteRecords, function(left, right)
		return tostring(left.robloxPath) < tostring(right.robloxPath)
	end)

	local stats = {
		discovered = 0,
		processed = 0,
		skippedClass = 0,
		uniqueBytecode = 0,
		decompiled = 0,
		cached = 0,
		duplicate = 0,
		failed = 0,
		bytecodeDumped = 0,
		carriedOver = 0,
		carriedRemotes = carriedRemoteCount,
		stoppedReason = nil,
		lastProcessedPath = nil,
		lastProcessedIndex = nil,
	}

	local sourceCache = {}
	local consecutiveFailures = 0
	local manifestLineCount = 0

	if CONFIG.RunScriptDecompile then
		print("[Potassium Native Exporter] phase=getscripts")
		writeCheckpoint("begin_script_list")
		local scripts = getScripts()
		stats.discovered = #scripts
		print(("[Potassium Native Exporter] phase=getscripts done count=%d"):format(#scripts))
		table.sort(scripts, function(left, right)
			return left.Name < right.Name
		end)
		writeCheckpoint(("script_count=%d"):format(#scripts))
		print("[Potassium Native Exporter] phase=decompile")

		local limit = CONFIG.MaxScriptsToProcess or #scripts
		if limit < #scripts then
			warn(("[Potassium Native Exporter] MaxScriptsToProcess=%d (of %d)"):format(limit, #scripts))
		end

		for index, scriptInstance in ipairs(scripts) do
			if index > limit then
				stats.stoppedReason = ("stopped at MaxScriptsToProcess=%d"):format(limit)
				break
			end

			local className = scriptInstance.ClassName
			if not CONFIG.SkipClassNames[className] then
				local fullName = safeFullName(scriptInstance)
				stats.lastProcessedIndex = index
				stats.lastProcessedPath = fullName
				writeCheckpoint(("pre_decompile index=%d/%d path=%s"):format(index, #scripts, fullName))

				local hash, hashError = safeHash(scriptInstance)
				local cacheKey = hash or ("no_hash_" .. fullName:gsub("[^%w]", "_"))
				local sourcePath = CONFIG.OutputRoot .. "/sources/" .. cacheKey .. ".luau"
				local errorPath = CONFIG.OutputRoot .. "/errors/" .. cacheKey .. ".txt"

				local record = {
					index = index,
					name = scriptInstance.Name,
					className = className,
					robloxPath = fullName,
					pathSegments = pathSegments(scriptInstance),
					bytecodeHash = hash,
					sourceFile = nil,
					bytecodeFile = nil,
					bytecodeRobloxEncoded = CONFIG.BytecodeUsesRobloxEncoding,
					decompiler = nil,
					status = nil,
					sourceBytes = 0,
					error = hashError,
					lastSeenUnix = runStartedUnix,
				}
				seenScripts[fullName] = true

				local performedDecompile = false
				local cachedSource = nil
				if not CONFIG.OverwriteCachedSources and isFile(sourcePath) then
					local readOk, readResult = pcall(readFile, sourcePath)
					if readOk and type(readResult) == "string" and not looksLikeDecompilerFailure(readResult) then
						cachedSource = readResult
					end
				end

				if sourceCache[cacheKey] then
					local cached = sourceCache[cacheKey]
					record.status = cached.status == "decompiled" and "duplicate" or cached.status
					record.sourceFile = cached.sourceFile
					record.sourceBytes = cached.sourceBytes
					record.error = cached.error
					record.decompiler = cached.decompiler
					record.bytecodeFile = cached.bytecodeFile
					record.bytecodeRobloxEncoded = cached.bytecodeRobloxEncoded
					stats.duplicate += 1
				elseif cachedSource then
					record.status = "cached"
					record.sourceFile = sourcePath
					record.sourceBytes = #cachedSource
					record.decompiler = "potassium-native"
					stats.cached += 1
					stats.uniqueBytecode += 1
					sourceCache[cacheKey] = {
						status = record.status,
						sourceFile = record.sourceFile,
						sourceBytes = record.sourceBytes,
						error = record.error,
						decompiler = record.decompiler,
						bytecodeFile = record.bytecodeFile,
						bytecodeRobloxEncoded = record.bytecodeRobloxEncoded,
					}
				else
					performedDecompile = true
					stats.uniqueBytecode += 1
					local ok, result = pcall(nativeDecompile, scriptInstance)

					writeCheckpoint(
						("post_decompile index=%d ok=%s bytes=%s"):format(
							index,
							tostring(ok),
							ok and type(result) == "string" and tostring(#result) or "n/a"
						)
					)

					local success = ok
						and type(result) == "string"
						and #result > 0
						and not looksLikeDecompilerFailure(result)

					if success then
						writeFile(sourcePath, result)
						record.status = "decompiled"
						record.sourceFile = sourcePath
						record.sourceBytes = #result
						record.decompiler = "potassium-native"
						stats.decompiled += 1
						consecutiveFailures = 0
						if CONFIG.DumpBytecodeAlways then
							local relative = dumpBytecode(scriptInstance, cacheKey)
							if relative then
								record.bytecodeFile = relative
								stats.bytecodeDumped += 1
							end
						end
					else
						local reason = tostring(result)
						record.status = "failed"
						record.error = reason
						record.decompiler = "none"
						writeFile(
							errorPath,
							table.concat({
								"Roblox path: " .. fullName,
								"Class: " .. className,
								"Hash: " .. tostring(hash),
								"Error:",
								reason,
							}, "\n")
						)
						stats.failed += 1
						consecutiveFailures += 1

						if CONFIG.DumpBytecodeOnFailure or CONFIG.DumpBytecodeAlways then
							local relative, dumpError = dumpBytecode(scriptInstance, cacheKey)
							if relative then
								record.bytecodeFile = relative
								stats.bytecodeDumped += 1
							elseif dumpError then
								record.error = reason .. " | bytecode dump: " .. dumpError
							end
						end

						if
							ok
							and type(result) == "string"
							and string.find(string.lower(result), "https://lua.expert/", 1, true)
						then
							stats.stoppedReason = "decompile was replaced by or routed to lua.expert"
						elseif
							CONFIG.MaxConsecutiveFailures
							and consecutiveFailures >= CONFIG.MaxConsecutiveFailures
						then
							stats.stoppedReason = ("stopped after %d consecutive failures"):format(consecutiveFailures)
						end
					end

					sourceCache[cacheKey] = {
						status = record.status,
						sourceFile = record.sourceFile,
						sourceBytes = record.sourceBytes,
						error = record.error,
						decompiler = record.decompiler,
						bytecodeFile = record.bytecodeFile,
						bytecodeRobloxEncoded = record.bytecodeRobloxEncoded,
					}
				end

				stats.processed += 1
				manifestLineCount += 1
				appendFile(CONFIG.OutputRoot .. "/manifest.partial.jsonl", HttpService:JSONEncode(record) .. "\n")

				if performedDecompile then
					task.wait(CONFIG.CooldownSeconds)
				end

				if index % CONFIG.YieldEvery == 0 then
					print(
						("[Potassium Native Exporter] %d/%d | ok=%d cached=%d duplicate=%d failed=%d skipped=%d bytecode=%d"):format(
							index,
							math.min(limit, #scripts),
							stats.decompiled,
							stats.cached,
							stats.duplicate,
							stats.failed,
							stats.skippedClass,
							stats.bytecodeDumped
						)
					)
					task.wait()
					maybeCollectGarbage(1, index)
				end

				if stats.stoppedReason then
					warn("[Potassium Native Exporter] " .. stats.stoppedReason)
					break
				end
			else
				stats.skippedClass += 1
			end
		end
		writeCheckpoint("end_script_decompile")
	else
		warn("[Potassium Native Exporter] Script decompile SKIPPED (RunScriptDecompile=false)")
	end

	-- Scripts from earlier runs that this run did not see (not loaded now, or past MaxScriptsToProcess) stay.
	do
		local extra = unseenCarry(carriedScripts, seenScripts, scriptKey)
		for _, record in ipairs(extra) do
			manifestLineCount += 1
			record.index = manifestLineCount
		end
		stats.carriedOver = #extra
		if #extra > 0 then
			appendFile(CONFIG.OutputRoot .. "/manifest.partial.jsonl", encodeLines(extra, jsonEncode))
		end
	end
	carriedScripts, carriedRemotes = nil, nil
	if CONFIG.KeepPreviousRuns then
		-- The carry is in manifest.partial.jsonl / remotes.partial.jsonl now; clear the in-progress copies.
		writeFile(CONFIG.OutputRoot .. "/manifest.previous.jsonl", "")
		writeFile(CONFIG.OutputRoot .. "/remotes.previous.jsonl", "")
	end

	sourceCache = nil
	maybeCollectGarbage(1, 1)

	local report = {
		schemaVersion = 2,
		format = "potassium-native-export",
		formatVersion = 1,
		owner = "Ahlstarr Mayijshan",
		executor = tostring(executorName),
		executorVersion = tostring(executorVersion),
		placeId = game.PlaceId,
		gameId = game.GameId,
		generatedAtUnix = (function()
			local ok, t = pcall(os.time)
			return ok and t or 0
		end)(),
		outputRoot = CONFIG.OutputRoot,
		stats = stats,
		manifestLineCount = manifestLineCount,
		manifestPartialPath = CONFIG.OutputRoot .. "/manifest.partial.jsonl",
		remoteCount = #remoteRecords,
		remotes = remoteRecords,
		lightweightFinalManifest = CONFIG.LightweightFinalManifest == true,
		tovek = {
			bytecodeOnFailure = CONFIG.DumpBytecodeOnFailure == true,
			robloxEncoded = CONFIG.BytecodeUsesRobloxEncoding == true,
		},
	}

	writeFile(CONFIG.OutputRoot .. "/summary.json", HttpService:JSONEncode(stats))

	local remotesOk, remotesJson = pcall(function()
		return HttpService:JSONEncode(remoteRecords)
	end)
	if remotesOk then
		writeFile(CONFIG.OutputRoot .. "/remotes.json", remotesJson)
	else
		warn("[Potassium Native Exporter] remotes.json skipped: " .. tostring(remotesJson))
		writeFile(CONFIG.OutputRoot .. "/remotes.json", "[]")
	end

	local manifestOk, manifestJson = pcall(function()
		return HttpService:JSONEncode(report)
	end)
	if manifestOk then
		writeFile(CONFIG.OutputRoot .. "/manifest.json", manifestJson)
	else
		warn("[Potassium Native Exporter] manifest.json encode failed: " .. tostring(manifestJson))
		writeFile(
			CONFIG.OutputRoot .. "/manifest.json",
			HttpService:JSONEncode({
				schemaVersion = 2,
				format = "potassium-native-export",
				formatVersion = 1,
				outputRoot = CONFIG.OutputRoot,
				stats = stats,
				note = "Full report JSONEncode failed; use manifest.partial.jsonl",
			})
		)
	end

	local function writeConversionGuide()
		local state = if stats.stoppedReason then "Stopped early" else "Export completed"
		local lines = {
			"# Convert Raw Export to Rojo Project",
			"",
			("%s. Processed %d scripts (%d failed, %d bytecode files saved for offline Tovek)."):format(
				state,
				stats.processed,
				stats.failed,
				stats.bytecodeDumped
			),
		}
		if stats.stoppedReason then
			table.insert(lines, "Stop reason recorded in `summary.json` under `stoppedReason`.")
		end
		if stats.carriedOver > 0 or stats.carriedRemotes > 0 then
			table.insert(
				lines,
				("Kept from earlier runs on this place: %d scripts, %d remotes (`carriedOver: true`). Set `KeepPreviousRuns = false` to start fresh."):format(
					stats.carriedOver,
					stats.carriedRemotes
				)
			)
		end
		table.insert(
			lines,
			[[
1. Keep this entire folder together so relative source and bytecode paths stay valid.
2. Open Potassium Rojo TUI 0.5.0 and select this folder or `manifest.partial.jsonl`.
3. Choose an output location, press `C`, and confirm conversion.
4. Open the generated folder containing `default.project.json` and `src/` to work with Rojo.

Check `summary.json` and `errors/` for missing sources. Note: prefer the unified `Potassium Decompiler.luau` exporter for full Instance IDs, `Disabled`/`RunContext`, and Studio archives.
When background reference linking finishes, open `_ref/INDEX.md` and `_ref/REMOTES.md` to browse require and remote links.]]
		)
		writeFile(CONFIG.OutputRoot .. "/HOW-TO-CONVERT.md", table.concat(lines, "\n") .. "\n")
	end

	local guideOk, guideError = pcall(writeConversionGuide)
	if not guideOk then
		warn("[Potassium Native Exporter] Could not write conversion guide: " .. tostring(guideError))
	end

	print(
		("[Potassium Native Exporter] %s: %s | discovered=%d processed=%d ok=%d cached=%d dup=%d failed=%d remotes=%d bytecode=%d kept=%d"):format(
			if stats.stoppedReason
				then "Stopped early"
				elseif stats.failed > 0 then "Finished with errors"
				else "Complete",
			CONFIG.OutputRoot,
			stats.discovered,
			stats.processed,
			stats.decompiled,
			stats.cached,
			stats.duplicate,
			stats.failed,
			#remoteRecords,
			stats.bytecodeDumped,
			stats.carriedOver
		)
	)

	if stats.lastProcessedPath then
		print(
			("[Potassium Native Exporter] Last script touched: #%s %s (see crash_probe.log if client died on next)"):format(
				tostring(stats.lastProcessedIndex),
				stats.lastProcessedPath
			)
		)
	end

	return report
end

return oneExportAtATime(runExport)
