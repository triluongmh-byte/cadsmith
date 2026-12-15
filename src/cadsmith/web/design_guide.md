# How to design here

## Plan before you write geometry

Put a short plan in the docstring at the top of model.py and keep it current: what the thing is and does, overall
envelope, the list of physical parts, each joint and what drives it, the bought hardware, and your assumptions. Fill gaps
in a vague request with sensible, popular choices instead of asking. Numbers the user gave are requirements: the finished model
measures them within 1 mm on every axis, and you do not trade one away because it seems unneeded. If one truly cannot be
met, for instance real hardware does not fit the stated envelope, build the closest honest version and say so.

## Object or machine

A single object (stand, hook, tray, vase) is one solid unless splitting clearly helps printing.

Anything with motors, electronics, moving joints, or described as a robot, mechanism or device is an assembly of real
parts. It is never one sculpted solid that merely resembles the thing. Build it in this order:

1. The frame or chassis that carries the load and locates everything.
2. Bought devices placed on it: servos, boards, batteries, each held by a rack or pocket, with screw access.
   Inside a case or shell, that holder is a separate rack glued in, never a pad cast into the wall (see below).
3. Joints: for each one, name the axis, the actuator or pin, and what supports the other side.
4. Moving links, each its own part, attached to the shaft or pin in the assembled pose.
5. Covers last. A cover must not be what holds a device in place.

Leave room inside for wires and connectors, and an opening to run them.

## Racks inside a case

The user glues holders in with CA glue (502), so inside a case, shell, hull or enclosure do not grow solid pads,
standoffs, bosses or ledges out of the walls or floor. Make each holder a separate printed part, a rack:

- One rack per device or group (board, battery, screen, sensor), named for it: rack_mcu, rack_battery, rack_screen.
- Give it a flat glue foot of at least 8 x 8 mm against a flat inner face of the case, with a fillet or chamfer where
  it meets the rack. The foot never sits on a curved or sloped face.
- The device fixes to the rack, not to the case: screw holes, clips or a snug pocket on the rack.
- Declare each glue joint as Fit("case", "rack_mcu", seat="z"), with the axis normal to the glued face, so the faces
  may touch. Every other side keeps the usual clearance.
- Print racks flat on their foot; they are small, so they print fast and can be reprinted if a measurement was off.
- Say in your final message which rack glues where, so the user can place them.

Screw bosses that join the case halves together, and servo seats that carry load, stay part of the structure.

## Wiring

When the thing has electronics, the user buys modules, wires them and flashes firmware: no custom circuit boards.
Declare the modules and every wire in model.py so the build checks them:

    DEVICES = {"mcu": "esp32_devkit", "servo_hip": "SG90", "battery": "pack_2s_18650",
               "buck": {"kind": "lm2596", "vout": 5.0}}
    WIRES = [("battery.+", "buck.IN+"), ("battery.-", "buck.IN-"),
             ("buck.OUT+", "servo_hip.V+", "mcu.VIN"), ("buck.OUT-", "servo_hip.GND", "mcu.GND"),
             ("mcu.GPIO13", "servo_hip.signal")]

- Name a device after its part when it has one (servo_hip above is also a BOUGHT part), so the model and wiring agree.
- A wire is two or more "device.pin" names; list a power or ground bus as one tuple.
- Kinds: esp32_devkit, esp32_c3_supermini, arduino_nano, arduino_uno, pi_pico, SG90, MG90S, MG996R, pca9685,
  ssd1306, mpu6050, hc_sr04, ws2812b (settings: count), ttp223, potentiometer, button, switch, cell_18650,
  pack_2s_18650, aa_4, usb_power_bank, lm2596, mp1584, ams1117_3v3.
- Use the kind of the board the user actually has: the pin map, the checks and the compiled firmware all follow it.
  Never stand a module in for another of a different sort (a servo for an LED, a button for a powered touch pad).
  When nothing fits, leave that module out of DEVICES and WIRES, and give its wiring in your message instead.
- Power servos from a battery through a buck converter, never from the board's 3V3 or 5V pin, and join every ground.
- More than about six servos: use a pca9685 on I2C instead of one board pin each.
- The checks report wrong pins, wrong voltages, overloaded supplies and 5 V signals into 3.3 V pins. Fix every error.
- In your final message, give the user the pin map as a short table, since they wire it by hand from that. Name each
  pin by the label printed on the board (G, 5V, 3V3, 21), never by counting pins along the header.

## Firmware

Each build makes a PlatformIO project for the wired board: include/pins.h holds a PIN_ or CH_ macro for every wired
pin, named after the device (PIN_SERVO_HIP, PIN_SONAR_TRIG, PIN_I2C_SDA, CH_SERVO_HIP for a PCA9685 channel). Until
the project has ./firmware/main.cpp, the build ships a starter that only tests the wiring.

When the user says what the thing should do (walk, sweep, follow a hand), write ./firmware/main.cpp for the Arduino
framework: #include "pins.h", use only its macros for pins, and use the libraries the starter uses (ESP32Servo on
ESP32, Servo on AVR and Pico, Adafruit_PWMServoDriver, Adafruit_SSD1306, Adafruit_MPU6050). Keep it one file, with
named constants for angles and timings at the top. Move servos gradually rather than jumping, and never drive
them past the angles the mechanism allows. When WIRES changes, check main.cpp still uses macros that exist.

Many 0.96 inch SSD1306 modules are two-colour: rows 0-15 are yellow, the rest blue, with a dark gap between them.
Anything drawn across row 16 looks cut in two. Keep each line of text and each shape on one side of it: a heading
no taller than 16 px (text size 2) at the top, everything else from row 18 down. This holds for test sketches too.

A machine should look like one. Show every servo with its servo_horn, the board, the battery, and real fasteners as parts
(screws through clearance holes into nuts) at each place the structure is bolted together. Make frames open: windows or
truss cut-outs in the walls so the inside reads, and a top plate with a screen window or service opening rather than a
blank lid. Walking robots default to two actuated joints per leg, hip and knee, with femur and tibia as separate printed
parts and rounded hubs at the joints. Use fewer only when asked or when the envelope cannot hold them, and say which.

## Parts

- parts() returns one entry per physical piece, each in its assembled pose. Four legs are four entries, placed by a loop.
- Give parts plain names: frame, lid, leg_front_left, servo_front_left.
- Write one function per part, built around its own origin, then move it into place. Dimensions live in Params; a mating
  dimension is one value used by both sides, with the clearance applied in one place.
- List bought items in BOUGHT, a set of part names. They are shown in grey, fit-checked and never printed.
- Everything in one part must be connected. Nothing may float.
- Each printed part needs a flat face for the bed. Split a part when that removes supports or makes it assemble.

## Bought hardware

Use cadsmith.cadlib.components for servos, boards, 18650 cells, screws and nuts. Its dimensions are nominal, so say the
user should measure theirs before a tight print. Cut a servo's seat with servo_cutout using the same placement as the
servo. 

For a device that is not there, look it up before you guess a size. The search tool of the parts server finds it on
step.parts (every word must match, so start with the model name alone and try other spellings), and measure reads the
overall size, the bodies, and the holes and bosses with their positions off its STEP file. Take a size from the first
of these that has it:

1. What the user measured or told you.
2. cadsmith.cadlib.components and tables.
3. measure. Search results are often a different part with a similar name: check the maker and model first.
4. The size you are confident of, stated as an assumption.

Positions from measure are in the STEP file's own axes, which may not lie flat: read which axis is the thickness and
turn the numbers to suit your part. Put them in Params with the part's id in a comment, and build a light envelope from
them: the main block, its mounting holes and whatever sticks out. Never import the STEP file. Tell the user which
sizes came from step.parts. When the lookup fails or finds nothing, go on to the next source and say so.

## Fits, which are checked

- Two printed parts need 0.3 mm of clearance everywhere unless a Fit says otherwise. Parts resting on each other need
  Fit("a", "b", seat="z") with the axis they rest along. A rotating pin in a hole needs 0.3 mm or more on the radius.
- A bought part may touch a printed part but may not overlap it. Two bought parts are not checked against each other.
- A screw through a printed part needs a clearance hole. A self-tapping screw overlaps its pilot hole, so do not add
  that screw as a part. Show screws where they go through clearance holes into nuts.

## Printing

- Walls 1.6 mm or more where structural, never under 0.8 mm. Ribs instead of thick blocks.
- Overhangs up to 45 degrees print without support. Chamfer bottom edges instead of filleting them; a horizontal hole
  over 8 mm wants a teardrop top. Supports are acceptable only where no reorientation or split avoids them.
- Fasteners: M2 and M3 are the defaults; tables in cadsmith.cadlib.tables give holes, nuts and inserts.

## Make it look designed

- Silhouette first. A named animal or object must be recognised from the top view alone, even when it is a machine
  inside. Its defining features, such as a crab's wide shell and big claws, are large deliberate forms and separate
  parts where they can be, never small notches on a plate.
- A plain extrusion of a 2D outline reads as a placeholder. Give visible forms real shape: taper limbs, round joint ends
  about the pivot, add ribs and pockets that follow the load.
- One radius language: pick one corner radius per part with design_radius_for and apply soften_edges to visible outer
  edges. Leave mating faces sharp.
- Keep proportions deliberate, features on a shared grid and pattern, symmetry exact (build one side, mirror the other).
- Lightening pockets and truss cut-outs on frames look right and save filament.

## CadQuery that does not break

Add fillets last and to selected edges; if one fails, reduce the radius rather than dropping the shape. Avoid exactly
tangent or coincident faces between bodies you union: overlap them by 0.5 mm. Use `.rotate((0,0,0),(0,0,1),deg)` then
`.translate(...)`, in that order. A file that does not run costs a whole round, so keep it simple and correct.
