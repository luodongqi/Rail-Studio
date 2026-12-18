(* IEC 61131-3 ST. Integration source, not a downloadable ISPSoft project.
   One cyclic instance. Map symbols as specified in plc/README.md.
   Preserve the original axis stop chain. Never drive Y outputs from this FB. *)
FUNCTION_BLOCK FB_RailS1S4
VAR_INPUT
    FirstScan : BOOL;
    Commissioned : BOOL;
    Healthy : BOOL;
    LocalReset : BOOL;
    AxisIdle : BOOL;
    AutoRunning : BOOL;
    ReverseDir : BOOL;
    AtS1 : BOOL;
    AtS4 : BOOL;
    Position : DINT;
    StraightGuard : DINT;
    MaxStraightHz : DINT;
    MaxCurveHz : DINT;
    ReqStraight : DINT;
    ReqCurve : DINT;
    ReqReverse : INT;
    ReqToken : INT;
    ReqBeat : INT;
    ReqEnable : INT;
END_VAR
VAR_OUTPUT
    Id1 : INT;
    Id4 : INT;
    Protocol : INT;
    Phase : INT;
    TokenEcho : INT;
    ReverseEcho : INT;
    StraightEcho : DINT;
    CurveEcho : DINT;
    LastEdge : INT;
    EdgeCount : INT;
    FaultCode : INT;
    ScanCount : INT;
    StraightLimit : DINT;
    CurveLimit : DINT;
    GuardEcho : DINT;
    OwnsAxis : BOOL;
    RunPermit : BOOL;
    StopRequest : BOOL;
    SignedHz : DINT;
END_VAR
VAR
    HeartbeatTimer : TON;
    PrevBeat : INT;
    PrevS1 : BOOL;
    PrevS4 : BOOL;
    RiseS1 : BOOL;
    RiseS4 : BOOL;
    EmptyRequest : BOOL;
    LimitsReady : BOOL;
    DirCode : INT;
    EntryPin : INT;
    Pin : INT;
    StartPos : DINT;
    LockedGuard : DINT;
    LockedStraightLimit : DINT;
    LockedCurveLimit : DINT;
    Travel : DINT;
    ResetEdge : BOOL;
    PrevReset : BOOL;
END_VAR

Id1 := 21297;
Id4 := 21300;
Protocol := 1;
IF ScanCount=32767 THEN ScanCount := 0;
ELSE ScanCount := ScanCount+1;
END_IF;
StraightLimit := MaxStraightHz;
CurveLimit := MaxCurveHz;
GuardEcho := StraightGuard;
EmptyRequest := (ReqEnable=0) AND (ReqStraight=0) AND (ReqCurve=0)
    AND (ReqReverse=0) AND (ReqToken=0) AND (ReqBeat=0);
LimitsReady := Commissioned AND Healthy AND (StraightGuard>0)
    AND (MaxStraightHz>=201) AND (MaxStraightHz<=157479)
    AND (MaxCurveHz>=201) AND (MaxCurveHz<=10498);
RiseS1 := AtS1 AND NOT PrevS1;
RiseS4 := AtS4 AND NOT PrevS4;
PrevS1 := AtS1;
PrevS4 := AtS4;
ResetEdge := LocalReset AND NOT PrevReset AND NOT FirstScan;
PrevReset := LocalReset;
IF ReverseDir THEN
    DirCode := 1;
    EntryPin := 6;
ELSE
    DirCode := 0;
    EntryPin := 5;
END_IF;

IF FirstScan THEN
    Phase := 0;
    IF NOT EmptyRequest OR AutoRunning THEN Phase := 7; FaultCode := 8; END_IF;
END_IF;
IF (Phase=7) AND ResetEdge AND EmptyRequest AND AxisIdle AND NOT AutoRunning AND Healthy THEN
    Phase := 0;
END_IF;
IF EmptyRequest AND ((Phase=2) OR (Phase=6)) AND AxisIdle AND NOT AutoRunning THEN
    Phase := 0;
END_IF;
IF (Phase=0) OR (Phase=1) THEN
    TokenEcho := 0;
    ReverseEcho := 0;
    StraightEcho := 0;
    CurveEcho := 0;
    LastEdge := 0;
    EdgeCount := 0;
    FaultCode := 0;
    Phase := 0;
    IF LimitsReady AND AxisIdle AND NOT AutoRunning THEN Phase := 1; END_IF;
    IF NOT EmptyRequest THEN
        IF (Phase<>1) OR AtS1 OR AtS4 OR (ReqEnable<>1) OR (ReqToken<=0)
            OR (ReqBeat<=0) OR (ReqReverse<>DirCode) OR (ReqCurve<201)
            OR (ReqCurve>MaxCurveHz) OR (ReqStraight<ReqCurve)
            OR (ReqStraight>MaxStraightHz) THEN
            Phase := 7;
            FaultCode := 1;
        ELSE
            Phase := 2;
            TokenEcho := ReqToken;
            ReverseEcho := ReqReverse;
            StraightEcho := ReqStraight;
            CurveEcho := ReqCurve;
            PrevBeat := ReqBeat;
            LockedGuard := StraightGuard;
            LockedStraightLimit := MaxStraightHz;
            LockedCurveLimit := MaxCurveHz;
        END_IF;
    END_IF;
END_IF;

HeartbeatTimer(IN := (Phase>=2) AND (Phase<=5) AND (ReqBeat=PrevBeat), PT := T#250ms);
PrevBeat := ReqBeat;
IF (Phase>=2) AND (Phase<=6) THEN
    IF NOT LimitsReady OR (ReqEnable<>1) OR (ReqBeat<=0) OR (ReqToken<>TokenEcho)
        OR (ReqReverse<>ReverseEcho) OR (DirCode<>ReverseEcho)
        OR (ReqStraight<>StraightEcho) OR (ReqCurve<>CurveEcho)
        OR (LockedGuard<>StraightGuard) OR (LockedStraightLimit<>MaxStraightHz)
        OR (LockedCurveLimit<>MaxCurveHz)
        OR (StraightEcho>MaxStraightHz) OR (CurveEcho>MaxCurveHz) THEN
        FaultCode := 2;
    ELSIF HeartbeatTimer.Q THEN
        FaultCode := 3;
    ELSIF AtS1 AND AtS4 THEN
        FaultCode := 4;
    ELSIF (Phase=6) AND AutoRunning THEN
        FaultCode := 7;
    ELSIF Phase=2 THEN
        IF AtS1 OR AtS4 THEN FaultCode := 4;
        ELSIF AutoRunning THEN Phase := 3;
        END_IF;
    ELSIF (Phase>=3) AND (Phase<=5) THEN
        IF NOT AutoRunning THEN
            Phase := 6;
        ELSE
            IF Phase=5 THEN
                IF ReverseDir THEN Travel := StartPos-Position;
                ELSE Travel := Position-StartPos;
                END_IF;
                IF (Travel<0) OR (Travel>=StraightGuard) THEN FaultCode := 6; END_IF;
            END_IF;
            Pin := 0;
            IF RiseS1 THEN Pin := 5; END_IF;
            IF RiseS4 THEN Pin := 6; END_IF;
            IF Pin<>0 THEN
                IF Pin=LastEdge THEN
                    FaultCode := 5;
                ELSE
                    LastEdge := Pin;
                    IF EdgeCount=32767 THEN EdgeCount := 0;
                    ELSE EdgeCount := EdgeCount+1;
                    END_IF;
                    IF Pin=EntryPin THEN
                        Phase := 4;
                    ELSE
                        StartPos := Position;
                        Phase := 5;
                    END_IF;
                END_IF;
            END_IF;
        END_IF;
    END_IF;
    IF FaultCode<>0 THEN Phase := 7; END_IF;
END_IF;

OwnsAxis := (Phase>=2) OR NOT EmptyRequest;
RunPermit := (Phase>=3) AND (Phase<=5) AND AutoRunning AND LimitsReady;
StopRequest := (Phase=7) OR (OwnsAxis AND AutoRunning AND NOT RunPermit);
SignedHz := 0;
IF RunPermit THEN
    IF Phase=5 THEN SignedHz := StraightEcho;
    ELSE SignedHz := CurveEcho;
    END_IF;
    IF ReverseDir THEN SignedHz := -SignedHz; END_IF;
END_IF;
END_FUNCTION_BLOCK
