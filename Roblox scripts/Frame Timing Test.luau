local RunService = game:GetService("RunService")
assert(RunService:IsClient(), "Run this on the Roblox client.")
local DURATION_SECONDS = 15
local MAX_SAMPLES = 10000
local samples = {}
local over50ms = 0
local over100ms = 0
local totalMs = 0
print("[Frame test] Recording for 15 seconds...")
RunService.PreRender:Wait()
local started = os.clock()
local connection = RunService.PreRender:Connect(function(deltaTime)
    local frameMs = deltaTime * 1000
    if #samples < MAX_SAMPLES then
        samples[#samples + 1] = frameMs
        totalMs = totalMs + frameMs
        if frameMs > 50 then
            over50ms = over50ms + 1
        end
        if frameMs > 100 then
            over100ms = over100ms + 1
        end
    end
end)
task.wait(DURATION_SECONDS)
connection:Disconnect()
local elapsed = os.clock() - started
local count = #samples
if count == 0 then
    warn("[Frame test] No frame samples received.")
    return
end
table.sort(samples)
local function percentile(value)
    return samples[math.clamp(math.ceil(count * value), 1, count)]
end
print(string.format(
    "[Frame test] duration=%.2fs | frames=%d | average=%.2fms | p95=%.2fms | p99=%.2fms | max=%.2fms | >50ms=%d | >100ms=%d",
    elapsed, count, totalMs / count, percentile(0.95), percentile(0.99), samples[count], over50ms, over100ms
))
if count == MAX_SAMPLES then
    warn("[Frame test] Sample limit reached before recording ended.")
end
