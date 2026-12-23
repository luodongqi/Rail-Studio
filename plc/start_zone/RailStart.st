(* Cyclic, immediately before the OEM emergency logic and Auto/DPLSV.
   1 ready, 2 armed, 4 curve, 5 straight, 6 stopped, 7 latched fault.
   Only an echoed token committed in a later scan can start a job. *)
RsId := 21075;
RsVersion := 2;
RsSignature := 17747;
RsScan := ScanCounter;
RsStraightLimit := 157479;
RsCurveLimit := 5249;
RsGuard := 190339;
RsWatch := FALSE;
RsEmpty := (ReqFast = 0) AND (ReqSlow = 0) AND (ReqDir = 0) AND
           (ReqId = 0) AND (ReqBeat = 0) AND (ReqGear = 0) AND (ReqGo = 0);
RsIdle := (AutoStep = 0) AND NOT InMotion AND NOT AxisBusy AND (MotorRpm = 0);
RsBlocked := ServoAlarm OR EStop OR PanelStop OR HomeKey OR JogPlus OR JogMinus
             OR (HomeStep <> 0) OR Shuttle OR PanelRun;
RsReverse := 0;
IF Direction THEN RsReverse := 1; END_IF;
RsPins := 0;
IF AtA THEN RsPins := RsPins + 1; END_IF;
IF AtB THEN RsPins := RsPins + 2; END_IF;
IF AtLeft THEN RsPins := RsPins + 4; END_IF;
IF AtRight THEN RsPins := RsPins + 8; END_IF;

IF FirstCycle THEN
    RsState := 1;
    RsError := 0;
    WasPanelRun := PanelRun;
    WasReset := ServiceReset;
    ResetPending := FALSE;
    IF NOT RsEmpty THEN RsError := 8; RsState := 7; END_IF;
END_IF;

(* Require a complete local press/release while stopped. Never resume the old job. *)
IF ((RsState <> 7) AND (RsState <> 6)) OR NOT RsIdle OR RsBlocked OR PauseKey THEN
    ResetPending := FALSE;
ELSIF ServiceReset AND NOT WasReset THEN
    ResetPending := TRUE;
ELSIF ResetPending AND NOT ServiceReset THEN
    ResetPending := FALSE;
    ReqFast := 0; ReqSlow := 0; ReqDir := 0; ReqId := 0;
    ReqBeat := 0; ReqGear := 0; ReqGo := 0;
    LastBeat := 0; LastGo := 0;
    RsError := 0;
    RsState := 1;
    RsEmpty := TRUE;
END_IF;
WasReset := ServiceReset;

IF ((RsState = 6) OR (RsState = 2)) AND RsEmpty AND RsIdle AND NOT ServiceReset
    AND NOT RsBlocked AND NOT PauseKey THEN
    RsState := 1;
END_IF;

IF RsState = 1 THEN
    RsToken := 0; RsDir := 0; RsFast := 0; RsSlow := 0;
    RsSensor := 0; RsCount := 0; RsGear := 0; RsError := 0;
    IF NOT RsEmpty THEN
        IF NOT RsIdle OR RsBlocked OR PauseKey OR ServiceReset OR (ReqGo <> 0)
            OR (ReqId <= 0) OR (ReqBeat <= 0) OR (ReqDir <> RsReverse)
            OR ((ReqGear <> 1) AND (ReqGear <> 2))
            OR ((ReqGear = 2) AND (RsPins <> 0))
            OR (ReqSlow < 201) OR (ReqFast < ReqSlow)
            OR (ReqFast > RsStraightLimit) OR (ReqSlow > RsCurveLimit) THEN
            RsError := 1;
        ELSE
            RsState := 2;
            RsToken := ReqId; RsDir := ReqDir; RsGear := ReqGear;
            RsFast := ReqFast; RsSlow := ReqSlow;
            LastBeat := ReqBeat; StartPins := RsPins; StartPosition := AxisPos;
        END_IF;
    END_IF;
ELSIF (RsState = 2) OR (RsState = 4) OR (RsState = 5) THEN
    IF RsBlocked OR ServiceReset OR (ReqId <> RsToken) OR (RsToken <= 0) OR (ReqBeat <= 0)
        OR (ReqFast <> RsFast) OR (ReqSlow <> RsSlow) OR (ReqDir <> RsDir)
        OR (RsReverse <> RsDir) OR (ReqGear <> RsGear) OR ((RsGear <> 1) AND (RsGear <> 2))
        OR (RsFast > RsStraightLimit) OR (RsSlow > RsCurveLimit)
        OR (RsSlow < 201) OR (RsFast < RsSlow) THEN
        RsError := 2;
    ELSIF PauseKey THEN
        RsState := 6;
    ELSIF BeatExpired THEN
        RsError := 3;
    ELSIF (RsPins <> 0) AND (RsPins <> 1) AND (RsPins <> 2)
            AND (RsPins <> 4) AND (RsPins <> 8) THEN
        RsError := 4;
    ELSE
        RsWatch := ReqBeat = LastBeat;
        LastBeat := ReqBeat;
        IF RsState = 2 THEN
            IF NOT RsIdle OR (StartPins <> RsPins) OR (AxisPos <> StartPosition) THEN
                RsError := 4;
            ELSIF ReqGo <> 0 THEN
                IF ReqGo <> RsToken THEN
                    RsError := 1;
                ELSE
                    AxisPos := 0;
                    FastOrigin := 0;
                    RsState := 4;
                    IF RsGear = 2 THEN RsState := 5; END_IF;
                    AutoStep := 10;
                END_IF;
            END_IF;
        ELSIF (AutoStep <> 10) OR (ReqGo <> RsToken) THEN
            RsError := 2;
        ELSE
            (* Never reset the straight travel guard at the intermediate A/B gates. *)
            RsTravel := AxisPos;
            IF Direction THEN RsTravel := -AxisPos; END_IF;
            IF (RsTravel < 0) OR ((RsState = 5) AND
                ((RsTravel < FastOrigin) OR ((RsTravel - FastOrigin) > RsGuard))) THEN
                RsError := 6;
            END_IF;
            IF (RsPins <> 0) AND (RsPins <> LastPins) THEN
                IF RsPins = 1 THEN RsSensor := 3;
                ELSIF RsPins = 2 THEN RsSensor := 4;
                ELSIF RsPins = 4 THEN RsSensor := 5;
                ELSE RsSensor := 6;
                END_IF;
                IF RsCount = 32767 THEN RsCount := 0;
                ELSE RsCount := RsCount + 1;
                END_IF;
                IF (AtLeft AND NOT Direction) OR (AtRight AND Direction) THEN
                    RsState := 4;
                ELSE
                    IF RsState <> 5 THEN FastOrigin := RsTravel; END_IF;
                    RsState := 5;
                END_IF;
            END_IF;
        END_IF;
    END_IF;
ELSIF RsState = 6 THEN
    IF (NOT RsEmpty) AND ((ReqId <> RsToken) OR (ReqGo <> LastGo) OR PanelRun) THEN
        RsError := 7;
    END_IF;
ELSIF RsState <> 7 THEN
    RsError := 1;
END_IF;
LastGo := ReqGo;
LastPins := RsPins;
IF RsError <> 0 THEN RsState := 7; END_IF;

(* The OEM network executes DPLSV only for step 10. Stop has priority. *)
IF (RsState = 7) OR (RsState = 6) THEN
    AutoStep := 0;
    RsWatch := FALSE;
ELSIF (RsState = 4) OR (RsState = 5) THEN
    CmdHz := RsSlow;
    IF RsState = 5 THEN CmdHz := RsFast; END_IF;
    IF Direction THEN CmdHz := -CmdHz; END_IF;
END_IF;
LegacyRun := PanelRun AND NOT WasPanelRun AND (RsState = 1) AND RsEmpty
             AND NOT PauseKey AND NOT EStop AND NOT ServoAlarm AND NOT PanelStop;
WasPanelRun := PanelRun;
SkipLegacyZones := Shuttle OR (RsState <> 1);
HoldManual := RsState <> 1;
