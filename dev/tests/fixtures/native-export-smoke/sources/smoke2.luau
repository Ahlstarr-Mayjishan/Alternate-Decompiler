local function fn(list)
	local total = 0
	local count = 0

	for _, item in ipairs(list) do
		if item < 0 then
			continue
		end

		total += item
		count += 1
	end

	return total, count
end

local function fn2(i)
	local v = i
	return function(p)
		v += p
		return v
	end
end

local function fn3(...)
	local total = 0

	for i = 1, select("#", ...) do
		total += select(i, ...) * i
	end

	return total
end

for i = -3, 5 do
	local v, v2 = fn({ i, 2, -7, 4, 0 })
	local v3 = fn2(i)
	local v4 = v3(3)
	local v5 = v3(-1)
	local v6 = v > 8 and "high" or "low"
	local count = 0

	repeat
		count += 1
	until v2 <= count

	print(i, v, v2, v4, v5, v6, count, fn3(2, i, 4))
end
