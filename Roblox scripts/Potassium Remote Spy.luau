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
	pcall(function()
		local existing = uiRoot:FindFirstChild("PotassiumRemoteSpyHUD")
		if existing then
			existing:Destroy()
		end
	end)

	local TweenService = game:GetService("TweenService")
	local UserInputService = game:GetService("UserInputService")
	local tweenFast = TweenInfo.new(0.15, Enum.EasingStyle.Quint, Enum.EasingDirection.Out)
	local tweenMed = TweenInfo.new(0.22, Enum.EasingStyle.Quint, Enum.EasingDirection.Out)

	-- Shared Machined Obsidian-Slate tokens (WCAG 2.2 AA contrast verified)
	local THEME = {
		ShellBg = Color3.fromRGB(14, 16, 21),
		ShellStroke = Color3.fromRGB(48, 55, 68),
		CoreBg = Color3.fromRGB(20, 23, 30),
		CoreStroke = Color3.fromRGB(36, 42, 54),
		ControlBg = Color3.fromRGB(28, 33, 43),
		ControlHover = Color3.fromRGB(38, 45, 58),
		ControlPress = Color3.fromRGB(22, 26, 35),
		ControlStroke = Color3.fromRGB(54, 62, 78),
		Primary = Color3.fromRGB(29, 116, 198),
		PrimaryHover = Color3.fromRGB(38, 130, 214),
		PrimaryPress = Color3.fromRGB(23, 96, 166),
		DangerBg = Color3.fromRGB(56, 26, 32),
		DangerHover = Color3.fromRGB(78, 34, 42),
		DangerStroke = Color3.fromRGB(168, 66, 80),
		DangerText = Color3.fromRGB(244, 152, 164),
		TextPrimary = Color3.fromRGB(238, 242, 248),
		TextOnPrimary = Color3.fromRGB(247, 250, 255),
		TextMuted = Color3.fromRGB(160, 171, 189),
		FocusRing = Color3.fromRGB(122, 188, 255),
		RecDot = Color3.fromRGB(224, 92, 108),
		PausedDot = Color3.fromRGB(235, 179, 68),
		Success = Color3.fromRGB(52, 199, 134),
	}
	local EXP_W, EXP_H = 272, 92
	local COL_W, COL_H = 180, 36
	local TRAY_PAD = 4

	local gui = Instance.new("ScreenGui")
	gui.Name = "PotassiumRemoteSpyHUD"
	gui.ResetOnSpawn = false
	gui.DisplayOrder = 101
	gui.ZIndexBehavior = Enum.ZIndexBehavior.Sibling
	gui.Parent = uiRoot

	local shell = Instance.new("Frame")
	shell.Name = "Shell"
	shell.AnchorPoint = Vector2.new(1, 0)
	shell.Position = UDim2.new(1, -16, 0, 16)
	shell.Size = UDim2.fromOffset(EXP_W, EXP_H)
	shell.BackgroundColor3 = THEME.ShellBg
	shell.BorderSizePixel = 0
	shell.ClipsDescendants = true
	shell.Parent = gui

	local shellCorner = Instance.new("UICorner")
	shellCorner.CornerRadius = UDim.new(0, 14)
	shellCorner.Parent = shell

	local shellStroke = Instance.new("UIStroke")
	shellStroke.Color = THEME.ShellStroke
	shellStroke.Thickness = 1
	shellStroke.ApplyStrokeMode = Enum.ApplyStrokeMode.Border
	shellStroke.Parent = shell

	local core = Instance.new("Frame")
	core.Name = "Core"
	core.Position = UDim2.fromOffset(TRAY_PAD, TRAY_PAD)
	core.Size = UDim2.new(1, -TRAY_PAD * 2, 1, -TRAY_PAD * 2)
	core.BackgroundColor3 = THEME.CoreBg
	core.BorderSizePixel = 0
	core.ClipsDescendants = true
	core.Parent = shell

	local coreCorner = Instance.new("UICorner")
	coreCorner.CornerRadius = UDim.new(0, 10)
	coreCorner.Parent = core

	local coreStroke = Instance.new("UIStroke")
	coreStroke.Color = THEME.CoreStroke
	coreStroke.Thickness = 1
	coreStroke.ApplyStrokeMode = Enum.ApplyStrokeMode.Border
	coreStroke.Parent = core

	local header = Instance.new("Frame")
	header.Name = "Header"
	header.Position = UDim2.fromOffset(10, 4)
	header.Size = UDim2.new(1, -20, 0, 22)
	header.BackgroundTransparency = 1
	header.Active = true
	header.Parent = core

	local recDot = Instance.new("Frame")
	recDot.AnchorPoint = Vector2.new(0, 0.5)
	recDot.Position = UDim2.new(0, 0, 0.5, 0)
	recDot.Size = UDim2.fromOffset(7, 7)
	recDot.BackgroundColor3 = THEME.RecDot
	recDot.BorderSizePixel = 0
	recDot.Parent = header
	local dotCorner = Instance.new("UICorner")
	dotCorner.CornerRadius = UDim.new(0, 99)
	dotCorner.Parent = recDot

	local title = Instance.new("TextLabel")
	title.Size = UDim2.new(1, -40, 1, 0)
	title.Position = UDim2.fromOffset(13, 0)
	title.BackgroundTransparency = 1
	title.Font = Enum.Font.GothamBold
	title.TextSize = 12
	title.TextXAlignment = Enum.TextXAlignment.Left
	title.TextColor3 = THEME.TextPrimary
	title.TextTruncate = Enum.TextTruncate.AtEnd
	title.Text = "Remote Spy · REC (0)"
	title.Parent = header

	local collapseBtn = Instance.new("TextButton")
	collapseBtn.AnchorPoint = Vector2.new(1, 0.5)
	collapseBtn.Position = UDim2.new(1, 0, 0.5, 0)
	collapseBtn.Size = UDim2.fromOffset(24, 22)
	collapseBtn.BackgroundColor3 = THEME.ControlBg
	collapseBtn.BackgroundTransparency = 0.25
	collapseBtn.BorderSizePixel = 0
	collapseBtn.Font = Enum.Font.GothamBold
	collapseBtn.TextSize = 13
	collapseBtn.TextColor3 = THEME.TextMuted
	collapseBtn.Text = "-"
	collapseBtn.AutoButtonColor = false
	collapseBtn.Selectable = true
	collapseBtn.Parent = header
	local cbCorner = Instance.new("UICorner")
	cbCorner.CornerRadius = UDim.new(0, 5)
	cbCorner.Parent = collapseBtn

	local body = Instance.new("Frame")
	body.Name = "Body"
	body.Position = UDim2.fromOffset(10, 28)
	body.Size = UDim2.new(1, -20, 1, -34)
	body.BackgroundTransparency = 1
	body.Parent = core

	local info = Instance.new("TextLabel")
	info.Size = UDim2.new(1, 0, 0, 15)
	info.Position = UDim2.fromOffset(0, 0)
	info.BackgroundTransparency = 1
	info.Font = Enum.Font.Code
	info.TextSize = 11
	info.TextXAlignment = Enum.TextXAlignment.Left
	info.TextTruncate = Enum.TextTruncate.AtEnd
	info.TextColor3 = THEME.TextMuted
	info.Text = state.outputFile
	info.Parent = body

	local function makeBtn(text, pos, size, style, onClick)
		local baseBg = if style == "primary"
			then THEME.Primary
			elseif style == "danger" then THEME.DangerBg
			else THEME.ControlBg
		local hoverBg = if style == "primary"
			then THEME.PrimaryHover
			elseif style == "danger" then THEME.DangerHover
			else THEME.ControlHover
		local strokeCol = if style == "primary"
			then THEME.PrimaryHover
			elseif style == "danger" then THEME.DangerStroke
			else THEME.ControlStroke
		local txtCol = if style == "primary"
			then THEME.TextOnPrimary
			elseif style == "danger" then THEME.DangerText
			else THEME.TextPrimary

		local btn = Instance.new("TextButton")
		btn.Size = size
		btn.Position = pos
		btn.BackgroundColor3 = baseBg
		btn.BorderSizePixel = 0
		btn.Font = if style == "primary" then Enum.Font.GothamBold else Enum.Font.GothamMedium
		btn.TextSize = 12
		btn.TextColor3 = txtCol
		btn.Text = text
		btn.AutoButtonColor = false
		btn.Selectable = true
		btn.Parent = body

		local c = Instance.new("UICorner")
		c.CornerRadius = UDim.new(0, 6)
		c.Parent = btn

		local st = Instance.new("UIStroke")
		st.Color = strokeCol
		st.Thickness = 1
		st.ApplyStrokeMode = Enum.ApplyStrokeMode.Border
		st.Parent = btn

		btn.MouseEnter:Connect(function()
			TweenService:Create(btn, tweenFast, { BackgroundColor3 = hoverBg }):Play()
		end)
		btn.MouseLeave:Connect(function()
			TweenService:Create(btn, tweenFast, { BackgroundColor3 = baseBg }):Play()
		end)
		btn.MouseButton1Down:Connect(function()
			TweenService:Create(btn, tweenFast, { BackgroundColor3 = THEME.ControlPress }):Play()
		end)
		btn.MouseButton1Up:Connect(function()
			TweenService:Create(btn, tweenFast, { BackgroundColor3 = hoverBg }):Play()
		end)
		btn.SelectionGained:Connect(function()
			st.Color = THEME.FocusRing
			st.Thickness = 2
		end)
		btn.SelectionLost:Connect(function()
			st.Color = strokeCol
			st.Thickness = 1
		end)
		btn.Activated:Connect(onClick)
		return btn
	end

	local toggleBtn
	toggleBtn = makeBtn("Pause", UDim2.new(0, 0, 0, 20), UDim2.new(0.32, -4, 0, 26), "secondary", function()
		state.recording = not state.recording
		toggleBtn.Text = if state.recording then "Pause" else "Resume"
		recDot.BackgroundColor3 = if state.recording then THEME.RecDot else THEME.PausedDot
	end)

	makeBtn("Save", UDim2.new(0.32, 2, 0, 20), UDim2.new(0.40, -4, 0, 26), "primary", function()
		local ok, msg = flushLog()
		info.TextColor3 = if ok then THEME.Success else THEME.DangerText
		info.Text = if ok then ("Saved " .. tostring(#state.events) .. " -> " .. msg) else ("Err: " .. msg)
	end)

	makeBtn("Stop", UDim2.new(0.72, 4, 0, 20), UDim2.new(0.28, -4, 0, 26), "danger", function()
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

	-- Drag support
	local dragging, dragStart, startPos = false, nil, nil
	header.InputBegan:Connect(function(input)
		if
			input.UserInputType == Enum.UserInputType.MouseButton1
			or input.UserInputType == Enum.UserInputType.Touch
		then
			dragging = true
			dragStart = input.Position
			startPos = shell.Position
		end
	end)
	table.insert(
		state.connections,
		UserInputService.InputChanged:Connect(function(input)
			if
				dragging
				and dragStart
				and startPos
				and (
					input.UserInputType == Enum.UserInputType.MouseMovement
					or input.UserInputType == Enum.UserInputType.Touch
				)
			then
				local d = input.Position - dragStart
				shell.Position =
					UDim2.new(startPos.X.Scale, startPos.X.Offset + d.X, startPos.Y.Scale, startPos.Y.Offset + d.Y)
			end
		end)
	)
	table.insert(
		state.connections,
		UserInputService.InputEnded:Connect(function(input)
			if
				input.UserInputType == Enum.UserInputType.MouseButton1
				or input.UserInputType == Enum.UserInputType.Touch
			then
				dragging = false
			end
		end)
	)

	-- Collapse to slim floating pill
	local collapsed = false
	collapseBtn.Activated:Connect(function()
		collapsed = not collapsed
		collapseBtn.Text = if collapsed then "+" else "-"
		body.Visible = not collapsed
		TweenService:Create(shell, tweenMed, {
			Size = UDim2.fromOffset(if collapsed then COL_W else EXP_W, if collapsed then COL_H else EXP_H),
		}):Play()
	end)

	task.spawn(function()
		while gui.Parent do
			title.Text = ("Remote Spy · %s (%d)"):format(if state.recording then "REC" else "PAUSED", #state.events)
			task.wait(0.5)
		end
	end)
end

return {
	state = state,
	flush = flushLog,
}
