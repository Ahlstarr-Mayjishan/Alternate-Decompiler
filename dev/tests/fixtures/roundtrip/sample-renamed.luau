local v1 = game:GetService("Players")
local v2 = {}
function v2.damage(p1, p2)
    if p2 > 10 then
        p1.Health = p1.Health - p2 * 2
    else
        p1.Health = p1.Health - 1
    end
    return p1.Health
end
local function v3(p3)
    local v4 = 0
    for _, v5 in ipairs(p3) do
        if v5 ~= nil then v4 = v4 + v5 end
    end
    for v6 = 1, 5 do v4 = v4 + v6 end
    return v4, #p3
end
v2.loop = v3
v1.PlayerAdded:Connect(function(p4) print(p4.Name, "joined") end)
return v2
