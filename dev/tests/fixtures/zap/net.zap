opt server_output = "out/server.luau"
opt client_output = "out/client.luau"

event Attack = {
	from: Client,
	type: Reliable,
	call: SingleSync,
	data: struct {
		combo: u16,
		power: f32,
	},
}

event Damage = {
	from: Server,
	type: Reliable,
	call: SingleSync,
	data: struct {
		amount: u8,
		crit: boolean,
	},
}
