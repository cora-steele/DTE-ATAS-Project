# Speaker notes for Cora

**Aim for about 2½ minutes** across these six slides. The main idea is that aircraft movements connect the vertiports. We tested two ways to handle those movements with smaller planners.

## Distributed optimisation

### Slide 32 · Distributed Optimisation Across Subnetworks

**Main idea:** Each region plans locally and coordinates flights across the shared link.

“Each region schedules its own flights and assigns its aircraft. Every five minutes, the planners exchange messages so a coordinator can line up flight slots and aircraft availability at the gateways.”

### Slide 33 · Distributed Optimisation: What We Found

**Main idea:** The extra coordination bought very little on this network.

“Over five simulated days, the coordinated planners served 78.7% of passengers, about the same as the separate regions at 78.8%. One joint planner reached 79.9%. Coordination took about seven seconds per plan versus about half a second for the joint planner. Only around 20 of 170 daily trips crossed the link, so there was little traffic to coordinate.”

## Decentralised vertiports

### Slide 34 · Decentralised Vertiports: the Idea

**Main idea:** Each vertiport makes its own decisions using local information and a shared offline table.

“Each site replans every five minutes using its own passengers and parked aircraft, plus aircraft due to land there within five minutes. The crosses show that the sites exchange no live planning messages. They all have the value table before operations begin.”

### Slide 35 · Decentralised Vertiports: the Model

**Main idea:** The local planner weighs the benefit of sending an aircraft against the benefit of keeping it.

“The planner checks its own pads, stands and chargers. Once an aircraft leaves, it drops out of that site's fleet count. For an empty flight to be worthwhile, the extra value at the destination needs to cover the carbon penalty and the local service the site would give up.”

### Slide 36 · Decentralised Vertiports: the Value Table

**Main idea:** The table estimates how useful one extra aircraft would be at each site and time.

“Think of this as a price list in passenger waiting-minutes. We simulated 30 days and asked the central planner how much an extra aircraft at each site and time would improve the objective. We averaged those estimates and used the table during operations.”

### Slide 37 · Decentralised Vertiports: Results

**Main idea:** The planners rarely moved empty aircraft, so service stayed close to the simple rule.

“Over ten simulated days, the local planners served about 60% of passengers, close to the simple rule and well below the central planner's 89%. They made fewer than one empty repositioning flight per day, compared with about 16 centrally. They also served substantially fewer passengers, which matters when interpreting the lower CO₂ figure.”

## If asked about the methodology

- **Distributed:** The two regional plans are coupled at the gateways. The coordinator uses live exchanges to make the two plans agree on cross-region flights.
- **Decentralised:** The offline table approximates the future benefit of moving an aircraft across the network. A whole-day fleet linear programme (LP) is solved for each demand sample. A *shadow price* of the aircraft-balance constraint estimates the effect of one extra aircraft at that site and time. The local planner uses that value at the end of the 50-minute planning horizon when comparing aircraft sent away with aircraft kept.
