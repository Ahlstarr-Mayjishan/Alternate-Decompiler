--!nocheck
-- Potassium Remote Spy Logger (read-only observer for Potassium Rojo TUI --spy-log)
-- Records FireServer / InvokeServer / OnClientEvent payloads to JSONL without altering traffic.

local HttpService = game:GetService("HttpService")
local Players = game:GetService("Players")
local CoreGui = game:GetService("CoreGui")

local api = {
	writefile = writefile,
	appendfile = appendfile,
	hookmetamethod = hookmetamethod,
	newcclosure = newcclosure,
	getnamecallmethod = getnamecallmethod,
	getcallingscript = getcallingscript,
	checkcaller = checkcaller,
	getconnections = getconnections,
	getcallbackvalue = getcallbackvalue,
	gethui = gethui,
}

local MAX_EVENTS = 2500
local MAX_TABLE_KEYS = 20
local MAX_DEPTH = 3

local spyOpts = if type(getgenv) == "function" and type(getgenv().POTASSIUM_SPY_OPTIONS) == "table"
	then getgenv().POTASSIUM_SPY_OPTIONS
	else {}

local state = {
	recording = true,
	events = {},
	outputFile = if type(spyOpts.OutputFile) == "string" and spyOpts.OutputFile ~= ""
		then spyOpts.OutputFile
		else ("remote_spy_log_%d.jsonl"):format(game.PlaceId),
	hookInstalled = false,
	connections = {},
	originalNamecall = nil,
}

local function validUtf8(value)
	local ok, length = pcall(utf8.len, value)
	return ok and length ~= nil
end

local function safeJsonString(value, maxBytes)
	local text = tostring(value or "")
	if maxBytes and #text > maxBytes then
		local cut = math.max(1, maxBytes - 3)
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
	if value ~= value or value == math.huge or value == -math.huge then
		return tostring(value)
	end
	return value
end

local function fullPath(inst)
	local ok, path = pcall(function()
		return inst:GetFullName():gsub("%.", "/")
	end)
	return safeJsonString(if ok and type(path) == "string" then path else tostring(inst))
end

local function serializeValue(value, depth)
	depth = depth or 0
	local kind = typeof(value)
	if kind == "nil" or kind == "boolean" then
		return value
	elseif kind == "number" then
		return safeJsonNumber(value)
	elseif kind == "string" then
		return safeJsonString(value, 120)
	elseif kind == "Instance" then
		return ("Instance<%s:%s>"):format(value.ClassName, fullPath(value))
	elseif kind == "Vector3" then
		return ("Vector3(%.2f, %.2f, %.2f)"):format(value.X, value.Y, value.Z)
	elseif kind == "Vector2" then
		return ("Vector2(%.2f, %.2f)"):format(value.X, value.Y)
	elseif kind == "CFrame" then
		local p = value.Position
		return ("CFrame(%.2f, %.2f, %.2f)"):format(p.X, p.Y, p.Z)
	elseif kind == "Color3" then
		return ("Color3(%d, %d, %d)"):format(
			math.floor(value.R * 255 + 0.5),
			math.floor(value.G * 255 + 0.5),
			math.floor(value.B * 255 + 0.5)
		)
	elseif kind == "UDim2" then
		return ("UDim2(%.2f,%d,%.2f,%d)"):format(value.X.Scale, value.X.Offset, value.Y.Scale, value.Y.Offset)
	elseif kind == "EnumItem" then
		return safeJsonString(tostring(value), 64)
	elseif kind == "table" then
		if depth >= MAX_DEPTH then
			return "{...}"
		end
		local out = {}
		local count = 0
		for k, v in pairs(value) do
			count += 1
			if count > MAX_TABLE_KEYS then
				out["__truncated"] = true
				break
			end
			out[safeJsonString(k, 48)] = serializeValue(v, depth + 1)
		end
		return out
	end
	return ("<%s>"):format(kind)
end

local function describeType(value)
	local kind = typeof(value)
	if kind == "Instance" then
		return "Instance<" .. tostring(value.ClassName) .. ">"
	end
	return kind
end

local function recordEvent(remote, method, direction, args, caller)
	if not state.recording or #state.events >= MAX_EVENTS then
		return
	end
	local count = math.min(if type(args.n) == "number" then args.n else #args, 8)
	local serialized = {}
	local argTypes = {}
	for i = 1, count do
		serialized[i] = serializeValue(args[i], 0)
		argTypes[i] = describeType(args[i])
	end
	local entry = {
		path = fullPath(remote),
		name = safeJsonString(remote.Name, 80),
		className = remote.ClassName,
		api = method,
		direction = direction,
		args = serialized,
		argTypes = argTypes,
		caller = if caller then fullPath(caller) else "",
		timestamp = os.time(),
	}
	table.insert(state.events, entry)
end

local function flushLog()
	if type(api.writefile) ~= "function" then
		warn("[Potassium Remote Spy] writefile unavailable; cannot save JSONL.")
		return false, "writefile unavailable"
	end
	local lines = table.create(#state.events)
	for i, item in ipairs(state.events) do
		local ok, encoded = pcall(HttpService.JSONEncode, HttpService, item)
		lines[i] = if ok then encoded else "{}"
	end
	local ok, err = pcall(api.writefile, state.outputFile, table.concat(lines, "\n") .. "\n")
	if not ok then
		return false, tostring(err)
	end
	return true, state.outputFile
end

-- Passive outbound observation via __namecall wrapped in newcclosure (never alters arguments or return values).
if type(api.hookmetamethod) == "function" and type(api.getnamecallmethod) == "function" then
	local oldNamecall
	local hookFn = function(self, ...)
		if state.recording and (type(api.checkcaller) ~= "function" or not api.checkcaller()) then
			local method = api.getnamecallmethod()
			if method == "FireServer" or method == "InvokeServer" then
				local isRemote = typeof(self) == "Instance"
					and (self:IsA("RemoteEvent") or self:IsA("UnreliableRemoteEvent") or self:IsA("RemoteFunction"))
				if isRemote then
					local caller = nil
					if type(api.getcallingscript) == "function" then
						local okC, c = pcall(api.getcallingscript)
						if okC then
							caller = c
						end
					end
					local packed = table.pack(...)
					pcall(recordEvent, self, method, "client->server", packed, caller)
				end
			end
		end
		if oldNamecall then
			return oldNamecall(self, ...)
		end
		return nil
	end
	if type(api.newcclosure) == "function" then
		local okWrap, wrapped = pcall(api.newcclosure, hookFn)
		if okWrap and type(wrapped) == "function" then
			hookFn = wrapped
		end
	end
	local ok, original = pcall(api.hookmetamethod, game, "__namecall", hookFn)
	if ok and type(original) == "function" then
		oldNamecall = original
		state.originalNamecall = original
		state.hookInstalled = true
	end
end

-- Snapshot active OnClientEvent / OnClientInvoke listeners via getconnections & getcallbackvalue on startup.
local function snapshotActiveListeners(inst)
	if inst:IsA("RemoteEvent") or inst:IsA("UnreliableRemoteEvent") then
		if type(api.getconnections) == "function" then
			local ok, conns = pcall(api.getconnections, inst.OnClientEvent)
			if ok and type(conns) == "table" then
				for _, conn in ipairs(conns) do
					local okF, fn = pcall(function()
						return conn.Function
					end)
					if okF and type(fn) == "function" then
						local src, ln, nm = "", 0, ""
						if type(debug) == "table" and type(debug.info) == "function" then
							local okI, s, l, n = pcall(debug.info, fn, "sln")
							if okI then
								src, ln, nm = tostring(s or ""), tonumber(l) or 0, tostring(n or "")
							end
						end
						if src ~= "[C]" then
							local callerScript = nil
							if type(getfenv) == "function" then
								local okE, fe = pcall(getfenv, fn)
								if okE and type(fe) == "table" and typeof(fe.script) == "Instance" then
									callerScript = fe.script
								end
							end
							pcall(
								recordEvent,
								inst,
								"OnClientEvent:Connect",
								"server->client",
								{ ("listener %s:%d"):format(nm, ln) },
								callerScript
							)
						end
					end
				end
			end
		end
	elseif inst:IsA("RemoteFunction") and type(api.getcallbackvalue) == "function" then
		local okCb, fn = pcall(api.getcallbackvalue, inst, "OnClientInvoke")
		if okCb and type(fn) == "function" then
			local callerScript = nil
			if type(getfenv) == "function" then
				local okE, fe = pcall(getfenv, fn)
				if okE and type(fe) == "table" and typeof(fe.script) == "Instance" then
					callerScript = fe.script
				end
			end
			pcall(recordEvent, inst, "OnClientInvoke", "server->client", { "live callback" }, callerScript)
		end
	end
end

-- Passive inbound observation for existing RemoteEvents under ReplicatedStorage.
local function watchInbound(inst)
	if inst:IsA("RemoteEvent") or inst:IsA("UnreliableRemoteEvent") or inst:IsA("RemoteFunction") then
		pcall(snapshotActiveListeners, inst)
	end
	if inst:IsA("RemoteEvent") or inst:IsA("UnreliableRemoteEvent") then
		local ok, conn = pcall(function()
			return inst.OnClientEvent:Connect(function(...)
				if state.recording then
					local packed = table.pack(...)
					pcall(recordEvent, inst, "OnClientEvent", "server->client", packed, nil)
				end
			end)
		end)
		if ok and conn then
			table.insert(state.connections, conn)
		end
	end
end

pcall(function()
	local rs = game:GetService("ReplicatedStorage")
	for _, desc in ipairs(rs:GetDescendants()) do
		watchInbound(desc)
	end
	table.insert(state.connections, rs.DescendantAdded:Connect(watchInbound))
end)

-- Minimal floating status HUD (can be hidden via getgenv().POTASSIUM_SPY_OPTIONS = { ShowUi = false })
local uiRoot = if spyOpts.ShowUi == false
	then nil
	else (type(api.gethui) == "function" and pcall(api.gethui) and api.gethui())
		or (Players.LocalPlayer and Players.LocalPlayer:FindFirstChildOfClass("PlayerGui"))
		or CoreGui

if uiRoot then
	local gui = Instance.new("ScreenGui")
	gui.Name = "PotassiumRemoteSpyHUD"
	gui.ResetOnSpawn = false
	gui.Parent = uiRoot

	local frame = Instance.new("Frame")
	frame.Size = UDim2.fromOffset(310, 96)
	frame.Position = UDim2.new(1, -326, 0, 16)
	frame.BackgroundColor3 = Color3.fromRGB(20, 24, 32)
	frame.BorderSizePixel = 0
	frame.Parent = gui

	local corner = Instance.new("UICorner")
	corner.CornerRadius = UDim.new(0, 8)
	corner.Parent = frame

	local title = Instance.new("TextLabel")
	title.Size = UDim2.new(1, -16, 0, 24)
	title.Position = UDim2.fromOffset(8, 6)
	title.BackgroundTransparency = 1
	title.Font = Enum.Font.GothamBold
	title.TextSize = 13
	title.TextXAlignment = Enum.TextXAlignment.Left
	title.TextColor3 = Color3.fromRGB(235, 240, 248)
	title.Text = "Potassium Remote Spy · REC (0)"
	title.Parent = frame

	local info = Instance.new("TextLabel")
	info.Size = UDim2.new(1, -16, 0, 18)
	info.Position = UDim2.fromOffset(8, 30)
	info.BackgroundTransparency = 1
	info.Font = Enum.Font.Code
	info.TextSize = 11
	info.TextXAlignment = Enum.TextXAlignment.Left
	info.TextColor3 = Color3.fromRGB(160, 175, 195)
	info.Text = state.outputFile
	info.Parent = frame

	local function makeBtn(text, x, w, color, onClick)
		local btn = Instance.new("TextButton")
		btn.Size = UDim2.fromOffset(w, 28)
		btn.Position = UDim2.fromOffset(x, 58)
		btn.BackgroundColor3 = color
		btn.BorderSizePixel = 0
		btn.Font = Enum.Font.GothamMedium
		btn.TextSize = 12
		btn.TextColor3 = Color3.fromRGB(255, 255, 255)
		btn.Text = text
		btn.Parent = frame
		local c = Instance.new("UICorner")
		c.CornerRadius = UDim.new(0, 6)
		c.Parent = btn
		btn.MouseButton1Click:Connect(onClick)
		return btn
	end

	local toggleBtn
	toggleBtn = makeBtn("Pause", 8, 86, Color3.fromRGB(64, 118, 224), function()
		state.recording = not state.recording
		toggleBtn.Text = if state.recording then "Pause" else "Resume"
	end)

	makeBtn("Save JSONL", 102, 108, Color3.fromRGB(42, 157, 98), function()
		local ok, msg = flushLog()
		info.Text = if ok then ("Saved " .. tostring(#state.events) .. " -> " .. msg) else ("Err: " .. msg)
	end)

	makeBtn("Stop", 218, 84, Color3.fromRGB(178, 58, 72), function()
		state.recording = false
		flushLog()
		for _, conn in ipairs(state.connections) do
			pcall(function()
				conn:Disconnect()
			end)
		end
		table.clear(state.connections)
		gui:Destroy()
	end)

	task.spawn(function()
		while gui.Parent do
			title.Text = ("Potassium Remote Spy · %s (%d)"):format(
				if state.recording then "REC" else "PAUSED",
				#state.events
			)
			task.wait(0.5)
		end
	end)
end

return {
	state = state,
	flush = flushLog,
}
