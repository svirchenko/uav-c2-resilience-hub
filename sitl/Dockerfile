# Lightweight ArduPilot Copter SITL container streaming MAVLink over UDP to C2 Core
FROM radarku/ardupilot-sitl:latest

COPY params/copter-resilience.parm /ardupilot/Tools/autotest/default_params/copter-resilience.parm

ENV VEHICLE=ArduCopter \
    HOME_LAT=50.4501 \
    HOME_LON=30.5234 \
    C2_TARGET=c2-core:14550

ENTRYPOINT ["/bin/sh", "-c", "sim_vehicle.py -v ArduCopter --no-mavproxy -L ${HOME_LAT},${HOME_LON},100,0 --add-param-file=/ardupilot/Tools/autotest/default_params/copter-resilience.parm --out=udpout:${C2_TARGET}"]
