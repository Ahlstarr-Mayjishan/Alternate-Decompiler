local Players = game:GetService("Players")
local M = {}
function M.damage(hum, amount)
	if amount > 10 then
		hum.Health = hum.Health - amount * 2
	else
		hum.Health -= 1
	end
	return hum.Health
end
local function loop(t)
	local n = 0
	for i, v in ipairs(t) do
		if v ~= nil then n += v end
	end
	for i = 1, 5 do n = n + i end
	return n, #t
end
M.loop = loop
Players.PlayerAdded:Connect(function(p) print(p.Name, "joined") end)
return M
