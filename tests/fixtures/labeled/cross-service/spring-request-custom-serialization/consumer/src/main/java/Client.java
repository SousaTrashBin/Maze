@FeignClient(name="producer", url="http://producer/api") interface Client { @PostMapping(value="/items", consumes="application/json") Integer send(@RequestBody Item body); }
